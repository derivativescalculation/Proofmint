"""ProofMint public API and web host.

    python -m indexer.api --rpc URL --system deployments/56-system.json --db proofmint-index.db --port 8080

Endpoints (JSON). Every list item carries its tx hash and block for on-chain traceability.
  GET  /api/config                      chain, contract addresses, emission parameters
  GET  /api/health                      indexer: contracts it follows, synced block vs chain head, staleness, event counts
  GET  /api/network                     current epoch, supply, lots, recent hashrate estimate
  GET  /api/epochs?limit=50             per-epoch work, proofs, miners, hashrate estimate
  GET  /api/epochs/<n>                  one epoch with all its proofs
  GET  /api/proofs?limit=50&miner=0x..  latest proofs ("inscriptions")
  GET  /api/miners?limit=50             leaderboard by work over the last 24 epochs
  GET  /api/miners/<addr>               dashboard: hashrate, earnings, rigs; proofs, claims, lots and balances
  GET  /api/lots/<id>                   lot provenance and history (404 if the lot does not exist)
  GET  /api/market                      open PROOF orders (live), recent trades, lot listings and bids
  GET  /api/anomalies                   monitoring alerts with thresholds
  GET  /api/profitability?hashrate_mhs=&power_w=&kwh_usd=&proof_usd=&bnb_usd=&submissions_per_epoch=
  POST /api/assist  {"question": "...", "telemetry": {...}}   mining assistant (same origin, rate limited)
  /                                      web app (web/)

`limit` is clamped to 1..200. Invalid input answers 400 {"error": "bad request"}; unexpected failures answer
500 {"error": "internal error", "id": "<id>"} and are logged server-side under that id (no exception text,
and so no RPC URL, ever reaches a client).
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import secrets
import sqlite3
import sys
import threading
import time
import traceback
from collections import OrderedDict, defaultdict, deque
from contextlib import contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from web3 import Web3
from web3.contract.contract import ContractFunction
from web3.exceptions import BadFunctionCallOutput, ContractLogicError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from indexer import analytics  # noqa: E402
from indexer.indexer import ABI, SCHEMA_VERSION, connect, indexed_contracts, init_db, schema_version, web3  # noqa: E402

WEB = ROOT / "web"
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
                ".woff2": "font/woff2", ".mp4": "video/mp4", ".jpg": "image/jpeg", ".webp": "image/webp", ".vtt": "text/vtt; charset=utf-8"}
MEDIA = {".mp4", ".jpg", ".webp", ".png"}  # already compressed: never gzip; video supports byte ranges (Safari requires them)
STATIC_CACHE: dict = {}  # web/ is part of the image, so file contents never change while the process runs

MAX_LIMIT = 200
MAX_BODY = 20_000
BATCH_SIZE = 20             # public BSC RPC rejects batches over 100 and rate-limits eth_call batches from ~30
ORDER_PAGE = 200            # activeOrders page size
MAX_ORDERS = 20_000         # safety bound on the live order book read
STALE_SECONDS = int(os.environ.get("PROOFMINT_STALE_SECONDS", "600"))
CLIENT_GONE = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
SUBMIT_GAS_ESTIMATE = 1_100_000  # gas of one proof submission (docs/GAS.md)
MAX_RIG_BALANCES = 20
MEDIA_CHUNK = 2 * 1024 * 1024  # largest byte range answered at once (video)
RATE_LIMIT_HINTS = ("-32005", "rate limit", "batch length", "batch size", "batch too large", "limit exceeded",
                    "too many requests", "429", "-32029")
# Browser-side RPC hosts per chain (the wallet modal's read transport, wallet/src/lib/wagmi.ts). Local chains
# read through the wallet, which in tests is an in-page provider talking to a local node.
CSP_CONNECT = {56: ["https://bsc-dataseed.bnbchain.org", "https://56.rpc.thirdweb.com"],
               97: ["https://data-seed-prebsc-1-s1.bnbchain.org:8545"]}
CSP_LOCAL = ["http://127.0.0.1:*", "http://localhost:*"]


class BadRequest(Exception):
    """Invalid client input. Always answered with the fixed message "bad request"."""


class NotFound(Exception):
    pass


def clamp_limit(raw, default: int = 50) -> int:
    if raw is None or raw == "":
        return default
    try:
        n = int(raw)
    except (TypeError, ValueError):
        raise BadRequest from None
    return max(1, min(MAX_LIMIT, n))


def parse_int(raw, lo: int = 0, hi: int = 2**63 - 1) -> int:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        raise BadRequest from None
    if not lo <= n <= hi:
        raise BadRequest
    return n


def parse_addr(raw) -> str:
    if not isinstance(raw, str) or not Web3.is_address(raw):
        raise BadRequest
    return Web3.to_checksum_address(raw)


def is_rate_limited(exc: BaseException) -> bool:
    msg = f"{type(exc).__name__} {exc}".lower()
    return any(h in msg for h in RATE_LIMIT_HINTS)


def csp_header(chain_id: int) -> str:
    connect_src = ["'self'", *CSP_CONNECT.get(chain_id, CSP_LOCAL),
                   *[u for u in os.environ.get("PROOFMINT_CSP_CONNECT", "").split() if u]]
    return "; ".join([
        "default-src 'self'", "script-src 'self'", "style-src 'self' 'unsafe-inline'", "img-src 'self' data:",
        "font-src 'self'", "media-src 'self'", f"connect-src {' '.join(connect_src)}", "object-src 'none'",
        "base-uri 'self'", "form-action 'self'", "frame-ancestors 'none'"])


EV_COLS = "SELECT block, log_index, tx, ts, args FROM events"


def ev_rows(db, sql: str, params=()) -> list[dict]:
    """Rows of `events` as the API has always shaped them: position, tx, time and the decoded arguments."""
    return [{"block": b, "logIndex": li, "tx": tx, "ts": ts, **json.loads(a)} for b, li, tx, ts, a in db.execute(sql, params)]


def chunks(seq, n):
    seq = list(seq)
    return [seq[i:i + n] for i in range(0, len(seq), n)]


class Api:
    """Request handlers run on many threads. web3's batch mode is per instance and not thread-safe, so every
    thread gets its own Web3 connection and contract objects (`w3`, `mining`, `token`, `lots`, `market`)."""

    CONTRACTS = ("ProofMining", "ProofToken", "MiningLots", "ProofMarket", "LotMarket")
    CACHE_MAX = 2048
    OPTIONAL_RETRY_DELAY = 1.0  # seconds, doubled per attempt (start-up reads of optional getters)

    def __init__(self, rpc: str, system: dict, db_path: str):
        self.rpc = rpc
        self.system = system
        self.db_path = db_path
        self._cache: OrderedDict[str, tuple[float, object]] = OrderedDict()
        self.lock = threading.Lock()
        self._ensure_schema()
        self._abi = {k: json.loads((ABI / f"{k}.json").read_text()) for k in self.CONTRACTS if system.get(k)}
        self._local = threading.local()
        f = self.mining.functions
        self.cfg = {"chainId": self.w3.eth.chain_id, "genesis": f.genesis().call(), "epochLength": f.epochLength().call(),
                    "submissionGrace": f.submissionGrace().call(), "tableSize": f.tableSize().call(),
                    "initialEpochReward": str(f.initialEpochReward().call()), "halvingInterval": f.halvingInterval().call(),
                    "cap": str(self.token.functions.cap().call()), "symbol": self.token.functions.symbol().call(),
                    "lotSize": str(self.lots.functions.lotSize().call()) if self.lots else "0",
                    "contracts": {k: v for k, v in system.items() if k in ("ProofMining", "ProofToken", "MiningLots", "ProofMarket", "LotMarket", "Treasury")},
                    "quotes": system.get("quotes", {}),
                    "notice": os.environ.get("PROOFMINT_NOTICE") or system.get("notice", "")}
        # The site opens trading a week after mining starts, so early rewards spread before prices form.
        opens = os.environ.get("PROOFMINT_MARKET_OPENS_AT") or system.get("marketOpensAt")
        self.cfg["marketOpensAt"] = int(opens) if opens is not None else self.cfg["genesis"] + 7 * 86400
        # Optional getters: absent only if the ABI lacks them or the deployed contract reverts (no such function).
        # A network error retries and then fails start-up rather than publishing "no fee, no tiers".
        fee = self._optional("ProofMining", "feeBps", lambda: (f.feeBps().call(), f.feeRecipient().call()))
        self.cfg["miningFeeBps"], self.cfg["miningFeeRecipient"] = fee if fee is not None else (0, None)
        tiers = self._optional("ProofMining", "tiers", lambda: (f.tiers().call(), f.maxSupply().call()))
        self.tiered = tiers is not None
        if tiers is not None:
            (hs, rw), max_supply = tiers
            self.cfg["tiers"] = [{"hashrate": h, "reward": str(x)} for h, x in zip(hs, rw)]
            self.cfg["maxSupply"] = str(max_supply)
        else:
            self.cfg["tiers"] = []
        lot_market = self._tl().c.get("LotMarket")
        erc20 = json.loads((ABI / "ProofToken.json").read_text())
        self.cfg["takerFeeBps"] = self.market.functions.takerFeeBps().call() if self.market else 0
        self.cfg["lotTakerFeeBps"] = lot_market.functions.takerFeeBps().call() if lot_market else 0
        self.cfg["quoteDecimals"] = {a: self.w3.eth.contract(Web3.to_checksum_address(a), abi=erc20).functions.decimals().call()
                                     for a in self.cfg["quotes"].values()}
        self.stats = analytics.EpochStats(self.cfg["epochLength"])
        self.csp = csp_header(self.cfg["chainId"])

    def _optional(self, contract: str, name: str, call, attempts: int = 4, delay: float | None = None):
        """Result of `call()`, or None when `contract` does not have `name`: its ABI lacks the function, or the
        deployed contract reverts/returns nothing (deployments that predate it). Any other error (network,
        timeout, rate limit) is retried and then raised."""
        delay = self.OPTIONAL_RETRY_DELAY if delay is None else delay
        if not any(x.get("type") == "function" and x.get("name") == name for x in self._abi.get(contract, [])):
            return None
        for attempt in range(attempts):
            try:
                return call()
            except (ContractLogicError, BadFunctionCallOutput):
                return None
            except Exception as exc:
                if attempt == attempts - 1:
                    raise RuntimeError(f"start-up read of {contract}.{name}() failed after {attempts} attempts "
                                       f"({type(exc).__name__}); refusing to start with guessed parameters") from None
                time.sleep(delay * 2 ** attempt)

    def _ensure_schema(self):
        """The API reads through read-only connections; an older or missing database is migrated once here."""
        try:
            if Path(self.db_path).exists():
                with self.db() as db:
                    if schema_version(db) >= SCHEMA_VERSION:
                        return
        except sqlite3.Error:
            pass
        db = connect(self.db_path)
        try:
            init_db(db)
        finally:
            db.close()

    def _tl(self):
        t = self._local
        if not hasattr(t, "w3"):
            t.w3 = web3(self.rpc)
            t.c = {k: t.w3.eth.contract(Web3.to_checksum_address(self.system[k]), abi=a) for k, a in self._abi.items()}
        return t

    w3 = property(lambda self: self._tl().w3)
    mining = property(lambda self: self._tl().c["ProofMining"])
    token = property(lambda self: self._tl().c["ProofToken"])
    lots = property(lambda self: self._tl().c.get("MiningLots"))
    market = property(lambda self: self._tl().c.get("ProofMarket"))
    lot_market = property(lambda self: self._tl().c.get("LotMarket"))

    @contextmanager
    def db(self):
        """Read-only connection (the indexer is the only writer). WAL lets reads run during writes."""
        conn = sqlite3.connect(Path(self.db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=10, check_same_thread=False)
        try:
            conn.execute("PRAGMA busy_timeout=10000")
            yield conn
        finally:
            conn.close()

    def epoch_stats(self, db):
        return self.stats.get(db)

    def health(self):
        """Indexer status: which contracts the database holds events for, how far it has synced, whether it is
        still making progress, and event counts. `ok` is false when the indexer is stale or far behind."""
        with self.db() as db:
            meta = dict(db.execute("SELECT k, v FROM meta").fetchall())
            counts = db.execute("SELECT contract, name, COUNT(*), MAX(block) FROM events GROUP BY contract, name").fetchall()
        try:
            head = self.w3.eth.block_number
        except Exception as exc:
            self._log("health: chain head unavailable", exc)
            head = None
        indexed_to = int(meta["last_block"]) if "last_block" in meta else None
        expected = indexed_contracts(self.system)
        held = json.loads(meta["contracts"]) if "contracts" in meta else None
        lag = head - indexed_to if indexed_to is not None and head is not None else None
        last_sync = int(meta["last_sync_at"]) if "last_sync_at" in meta else None
        stale = last_sync is None or time.time() - last_sync > STALE_SECONDS
        return {"ok": held == expected and lag is not None and lag < 1200 and not stale, "chainId": self.cfg["chainId"],
                "contracts": expected, "databaseContracts": held, "contractsMatch": held == expected,
                "chainHead": head, "indexedTo": indexed_to, "lagBlocks": lag, "deployBlock": self.system.get("block"),
                "lastSyncAt": last_sync, "stale": stale, "staleAfterSeconds": STALE_SECONDS,
                "events": {f"{c}.{n}": {"count": k, "lastBlock": b} for c, n, k, b in counts}}

    def cached(self, key: str, ttl: float, fn):
        with self.lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < ttl:
                self._cache.move_to_end(key)
                return hit[1]
        val = fn()
        with self.lock:
            self._cache[key] = (time.time(), val)
            self._cache.move_to_end(key)
            while len(self._cache) > self.CACHE_MAX:  # bounded: oldest entries go first
                self._cache.popitem(last=False)
        return val

    @staticmethod
    def _log(what: str, exc: BaseException | None = None, ident: str | None = None):
        detail = "" if exc is None else f": {type(exc).__name__}: {exc}"
        print(time.strftime("%H:%M:%S"), f"[{ident}] " if ident else "", what, detail, sep="", flush=True)

    # -- RPC ---------------------------------------------------------------------------------------------
    def batch(self, calls, block=None, size: int = BATCH_SIZE, retries: int = 6, base_delay: float = 0.25):
        """Runs contract calls as JSON-RPC batches of at most `size` calls (public BSC endpoints reject large
        batches and rate-limit `eth_call` batches). A chunk that hits a rate or batch-size limit is retried with
        exponential backoff and, for batch-size errors, split in half. Results keep the order of `calls`.
        `block` pins every call to one block (consistent paging)."""
        out = []
        pending = deque(chunks(calls, max(1, size)))
        while pending:
            part = pending.popleft()
            res = self._batch_chunk(part, block, retries, base_delay)
            if res is None:  # the endpoint wants smaller batches: split, keep the order
                half = len(part) // 2
                pending.extendleft([part[half:], part[:half]])
                continue
            out.extend(res)
        return out

    def _batch_chunk(self, part, block, retries, base_delay):
        """One JSON-RPC batch with retries. None means "split me" (a batch-size error on a chunk of 2+ calls)."""
        for attempt in range(retries):
            try:
                with self.w3.batch_requests() as b:
                    for c in part:
                        b.add(c.call(block_identifier=block) if block is not None and isinstance(c, ContractFunction) else c)
                    res = list(b.execute())
                if len(res) != len(part):
                    raise RuntimeError("batch response length mismatch")
                return res
            except Exception as exc:
                if not is_rate_limited(exc) or attempt == retries - 1:
                    raise
                if "batch" in str(exc).lower() and len(part) > 1:
                    return None
                time.sleep(min(8.0, base_delay * 2 ** attempt) * (1 + secrets.randbelow(100) / 200))

    def chain_time(self) -> int:
        try:
            return self.cached("network", 10, self.network)["chainTime"]
        except Exception:
            return self.w3.eth.get_block("latest")["timestamp"]

    # -- handlers ----------------------------------------------------------------------------------------
    def network(self):
        f = self.mining.functions
        now = self.w3.eth.get_block("latest")["timestamp"]
        g, L = self.cfg["genesis"], self.cfg["epochLength"]
        cur = (now - g) // L if now >= g else None
        calls = [f.started(), f.lastOpenedEpoch(), f.proofCount(), self.token.functions.totalSupply()]
        if cur is not None:
            calls.append(f.epochState(cur) if self.tiered else f.epochReward(cur))
        if self.tiered:
            calls += [f.projectedNextReward(), f.emissionAssigned()]
        if self.lots:
            lf = self.lots.functions
            calls += [lf.outstanding(), lf.totalIssued(), lf.totalRedeemed(), self.token.functions.balanceOf(self.lots.address)]
        r = self.batch(calls)
        started, last_opened, proof_count, supply = r[:4]
        i = 4
        reward = None
        extra = {}
        if cur is not None:
            reward, i = (r[4][4] if self.tiered else r[4]), 5
        if self.tiered:
            (nxt, measured), assigned = r[i], r[i + 1]
            i += 2
            if cur is None:
                reward = int(self.cfg["initialEpochReward"])  # base tier until the network has run an epoch
            elif not started or last_opened != cur:
                reward = nxt  # not opened yet: what it will get when it opens
            extra = {"nextEpochReward": str(nxt), "measuredHashrate": measured, "emissionAssigned": str(assigned)}
        reward = None if reward is None else str(reward)
        with self.db() as db:
            stats = self.epoch_stats(db)
        # Completed epochs only: the epoch in progress has only part of its work so far.
        done = [e for e in sorted(stats) if cur is None or e < cur][-24:]
        recent = [stats[e]["hashrate_est"] for e in done if stats[e]["work"]]
        out = {"chainTime": now, "currentEpoch": cur, "started": started, "lastOpenedEpoch": last_opened,
               "proofCount": proof_count, "totalSupply": str(supply), "cap": self.cfg["cap"], "currentEpochReward": reward,
               "hashrateEstimate24": sum(recent) / len(recent) if recent else 0, "epochEndsAt": g + (cur + 1) * L if cur is not None else g,
               **extra}
        if self.lots:
            out["lots"] = {"outstanding": r[i], "issued": r[i + 1], "redeemed": r[i + 2], "backingHeld": str(r[i + 3])}
        return out

    def refresh_forever(self, interval: float = 3.0):
        """Keeps the network summary warm so requests never wait on the RPC."""
        while True:
            try:
                val = self.network()
                with self.lock:
                    self._cache["network"] = (time.time(), val)
            except Exception as exc:  # keep serving the last good value
                self._log("network refresh failed", exc)
            time.sleep(interval)

    def epochs(self, limit: int):
        limit = clamp_limit(limit)
        with self.db() as db:
            stats = self.epoch_stats(db)
        out = []
        for e in sorted(stats, reverse=True)[:limit]:
            s = stats[e]
            out.append({"epoch": e, "work": str(s["work"]), "proofs": s["proofs"], "miners": len(s["miners"]),
                        "hashrateEstimate": s["hashrate_est"], "opened": s.get("opened")})
        return out

    def proofs(self, limit: int, miner: str | None = None, epoch: int | None = None):
        """Latest proofs, newest first, straight from the (contract, name, block, log_index) index."""
        sql, params = EV_COLS + " WHERE contract='mining' AND name='ProofInscribed'", []
        if miner:
            sql += " AND addr=?"
            params.append(parse_addr(miner).lower())
        if epoch is not None:
            sql += " AND epoch=?"
            params.append(int(epoch))
        sql += " ORDER BY block DESC, log_index DESC LIMIT ?"
        params.append(int(limit))
        with self.db() as db:
            return ev_rows(db, sql, params)

    def miners(self, limit: int):
        limit = clamp_limit(limit)
        with self.db() as db:
            stats = self.epoch_stats(db)
        work = defaultdict(int)
        for e in sorted(stats)[-24:]:
            for m, w in stats[e]["miners"].items():
                work[m] += w
        total = sum(work.values()) or 1
        return [{"miner": m, "work": str(w), "share": w / total} for m, w in sorted(work.items(), key=lambda kv: -kv[1])[:limit]]

    def miner(self, addr: str):
        addr = parse_addr(addr)
        return self.cached(f"miner:{addr}", 5, lambda: self._miner(addr))

    def _miner(self, addr: str):
        low = addr.lower()
        with self.db() as db:
            mine = ev_rows(db, EV_COLS + " WHERE contract='mining' AND name='ProofInscribed' AND addr=? ORDER BY block, log_index", (low,))
            stats = self.epoch_stats(db)
            claims = ev_rows(db, EV_COLS + " WHERE contract='mining' AND name='Claimed' AND addr=? ORDER BY block, log_index", (low,))
            lots_ev = []
            if self.lots:
                for n in ("Credited", "LotIssued", "Withdrawn"):
                    lots_ev += [dict(e, event=n) for e in ev_rows(db, EV_COLS + " WHERE contract='lots' AND name=? AND addr=?", (n, low))]
                lots_ev.sort(key=lambda e: (e["block"], e["logIndex"]))
        net = self.cached("network", 10, self.network)
        # Epochs with work and no indexed claim: ask the chain what is still owed (0 once claimed).
        unsettled = sorted({p["epoch"] for p in mine} - {c["epoch"] for c in claims})[-500:]
        f = self.mining.functions
        calls = [self.token.functions.balanceOf(addr)] + [f.pendingReward(e, addr) for e in unsettled]
        if self.lots:
            lf = self.lots.functions
            calls += [lf.progress(addr), lf.credited(addr), lf.balanceOf(addr)]
        r = self.batch(calls)
        pending, rest = r[1:1 + len(unsettled)], r[1 + len(unsettled):]
        out = {"address": addr, "proofs": mine[::-1][:100], "claims": claims, "proofBalance": str(r[0])}
        if self.lots:
            out["lots"] = {"entitlement": str(rest[0]), "credited": str(rest[1]), "held": rest[2], "events": lots_ev}
        out["stats"] = self._miner_stats(addr, mine, stats, claims, dict(zip(unsettled, pending)), net)
        # BNB balances: the wallet itself, and each rig's gas wallet with roughly how many proofs it can still pay for
        submit_cost = SUBMIT_GAS_ESTIMATE * self.cached("gasPriceWei", 30, lambda: self.w3.eth.gas_price)
        out["bnbBalance"] = self._balance(addr)
        rigs = out["stats"]["rigs"]
        seen = {r["address"].lower() for r in rigs}
        for gas, last_seen in self.registered_rigs(addr):  # registered by the miner, maybe before any proof
            if gas.lower() in seen:
                next(r for r in rigs if r["address"].lower() == gas.lower())["registered"] = True
            else:
                rigs.append({"address": gas, "proofs": 0, "proofs24h": 0, "work24h": "0", "hashrate24h": 0.0,
                             "lastProof": None, "active": False, "registered": True, "registeredAt": last_seen})
        for rig in rigs[:MAX_RIG_BALANCES]:
            bal = self._balance(rig["address"])
            rig["bnbBalance"] = bal
            rig["proofsLeft"] = int(bal) // submit_cost if bal is not None and submit_cost else None
        return out

    # -- gas wallets registered by miners (signed by the gas wallet; stored next to the index database) --------
    def _rigs_db(self):
        db = sqlite3.connect(str(Path(self.db_path).with_name("rigs.db")), timeout=10)
        db.execute("CREATE TABLE IF NOT EXISTS rigs (payout TEXT, gas TEXT, first_seen INTEGER, last_seen INTEGER, "
                   "PRIMARY KEY (payout, gas))")
        return db

    def register_rig(self, body: dict) -> dict:
        from eth_account import Account
        from eth_account.messages import encode_defunct
        from reference.protocol import rig_registration_message
        payout, gas = parse_addr(body.get("payout")), parse_addr(body.get("gas"))
        ts, sig = parse_int(body.get("time"), 0, 2**40), body.get("signature")
        if payout == gas or not isinstance(sig, str) or len(sig) > 200 or abs(time.time() - ts) > 900:
            raise BadRequest
        msg = rig_registration_message(self.cfg["chainId"], self.cfg["contracts"]["ProofMining"], payout, gas, ts)
        try:
            signer = Account.recover_message(encode_defunct(text=msg), signature=sig)
        except Exception:
            raise BadRequest from None
        if signer != gas:
            raise BadRequest
        now = int(time.time())
        db = self._rigs_db()
        try:
            with db:
                db.execute("INSERT INTO rigs VALUES (?,?,?,?) ON CONFLICT(payout, gas) DO UPDATE SET last_seen=excluded.last_seen",
                           (payout, gas, now, now))
                db.execute("DELETE FROM rigs WHERE payout=? AND gas NOT IN (SELECT gas FROM rigs WHERE payout=? "
                           "ORDER BY last_seen DESC LIMIT ?)", (payout, payout, MAX_RIG_BALANCES))
        finally:
            db.close()
        return {"ok": True, "payout": payout, "gas": gas}

    def registered_rigs(self, payout: str) -> list[tuple[str, int]]:
        try:
            db = self._rigs_db()
            try:
                return db.execute("SELECT gas, last_seen FROM rigs WHERE payout=? ORDER BY last_seen DESC", (payout,)).fetchall()
            finally:
                db.close()
        except Exception:
            return []

    def balance(self, addr: str) -> dict:
        addr = parse_addr(addr)

        def load():
            bal = self._balance(addr)
            cost = SUBMIT_GAS_ESTIMATE * self.cached("gasPriceWei", 30, lambda: self.w3.eth.gas_price)
            return {"address": addr, "bnbBalance": bal, "proofsLeft": int(bal) // cost if bal is not None and cost else None}
        return self.cached(f"balance:{addr}", 10, load)

    def _balance(self, addr: str) -> str | None:
        try:
            return str(self.w3.eth.get_balance(addr))
        except Exception:  # a balance is a nicety: never fail the whole dashboard over it
            return None

    def _miner_stats(self, addr, mine, stats, claims, pending, net):
        """Dashboard figures for one miner. Hashrate is estimated from verified proofs: a proof at difficulty d
        stands for d expected hashes, so it is exact on average and noisy over short windows."""
        g, L, grace = self.cfg["genesis"], self.cfg["epochLength"], self.cfg["submissionGrace"]
        now = net["chainTime"]
        cur = net["currentEpoch"]
        work = lambda ps: sum(int(p["difficulty"]) for p in ps)
        since = lambda sec: [p for p in mine if p["ts"] >= now - sec]
        span = lambda sec: max(1, min(sec, now - g))
        last24 = since(86400)
        series, mine24, net24 = [], 0, 0
        if cur is not None:
            for e in range(max(0, cur - 23), cur + 1):
                st = stats.get(e)
                w = st["miners"].get(addr, 0) if st else 0
                mine24, net24 = mine24 + w, net24 + (st["work"] if st else 0)
                elapsed = L if e < cur else max(L // 6, now - (g + e * L))  # in-progress epoch: work so far over time so far
                series.append({"epoch": e, "hashrate": w / elapsed, "proofs": sum(1 for p in mine if p["epoch"] == e), "partial": e == cur})
        settled = lambda e: now >= g + (e + 1) * L + grace
        unclaimed = {e: v for e, v in pending.items() if v and settled(e)}
        in_progress = sum(v for e, v in pending.items() if not settled(e))
        share = mine24 / net24 if net24 else 0
        reward = int(net.get("currentEpochReward") or 0)
        rigs = {}
        for p in mine:
            k = rigs.setdefault(p["submitter"], {"address": p["submitter"], "proofs24h": 0, "work24h": 0, "proofs": 0, "lastProof": 0})
            k["proofs"] += 1
            k["lastProof"] = max(k["lastProof"], p["ts"])
            if p["ts"] >= now - 86400:
                k["proofs24h"] += 1
                k["work24h"] += int(p["difficulty"])
        rig_list = []
        for k in sorted(rigs.values(), key=lambda k: -k["lastProof"]):
            rig_list.append({**k, "work24h": str(k["work24h"]), "hashrate24h": k["work24h"] / span(86400), "active": now - k["lastProof"] <= 2 * L})
        return {"chainTime": now, "currentEpoch": cur,
                "hashrate1h": work(since(3600)) / span(3600), "hashrate24h": work(last24) / span(86400),
                "proofs24h": len(last24), "share24h": share, "lastProof": mine[-1]["ts"] if mine else None,
                "unclaimed": str(sum(unclaimed.values())), "unclaimedEpochs": len(unclaimed), "inProgress": str(in_progress),
                "claimedTotal": str(sum(int(c["amount"]) for c in claims)),
                "estPerDay": str(int(share * reward * (86400 // L) * (10_000 - self.cfg.get("miningFeeBps", 0)) / 10_000)),
                "series": series, "rigs": rig_list}

    def lot(self, lot_id: int):
        lot_id = parse_int(lot_id, 0, 2**256 - 1)
        lf = self.lots.functions
        info = lf.lotInfo(lot_id).call()
        if int(info[0], 16) == 0:  # never issued: the contract returns a zeroed record
            raise NotFound
        with self.db() as db:
            hist = ev_rows(db, EV_COLS + " WHERE contract='lots' AND name IN ('LotIssued', 'Redeemed', 'Transfer') AND item=?", (lot_id,)) \
                if lot_id < 2**63 else []
        owner = None
        try:
            owner = lf.ownerOf(lot_id).call()
        except Exception:
            pass
        return {"id": lot_id, "miner": info[0], "issuedAt": info[1], "entitlementStart": str(info[2]),
                "lotSize": self.cfg["lotSize"], "owner": owner, "redeemed": lf.isRedeemed(lot_id).call(),
                "history": sorted(hist, key=lambda e: (e["block"], e["logIndex"]))}

    def lots_owned(self, owner: str):
        """Current lots of `owner`: lots whose latest indexed ERC-721 Transfer went to `owner`, checked live."""
        owner = parse_addr(owner)
        with self.db() as db:
            ids = [r[0] for r in db.execute(
                "SELECT t.item FROM events t WHERE t.contract='lots' AND t.name='Transfer' AND t.addr=? AND NOT EXISTS ("
                " SELECT 1 FROM events u WHERE u.contract='lots' AND u.name='Transfer' AND u.item=t.item"
                " AND (u.block > t.block OR (u.block = t.block AND u.log_index > t.log_index))) ORDER BY t.item",
                (owner.lower(),))]
        live = []
        lf = self.lots.functions
        try:
            owners = self.batch([lf.ownerOf(i) for i in ids])
        except Exception:  # one burned id fails its whole chunk: check one by one
            owners = []
            for i in ids:
                try:
                    owners.append(lf.ownerOf(i).call())
                except Exception:
                    owners.append(None)
        live = [i for i, o in zip(ids, owners) if o == owner]
        return {"owner": owner, "lots": live, "lotSize": self.cfg["lotSize"]}

    def claimable(self, account: str):
        account = parse_addr(account)
        return self.cached(f"claimable:{account}", 5, lambda: self._claimable(account))

    def _claimable(self, account: str):
        """Epochs where `account` has work, the window has closed and something is still owed.
        Only epochs without an indexed Claimed event are asked about, one pendingReward call each (0 once claimed),
        in small batches."""
        low = account.lower()
        f = self.mining.functions
        now = self.chain_time()
        with self.db() as db:
            worked = {r[0] for r in db.execute(
                "SELECT DISTINCT epoch FROM events WHERE contract='mining' AND name='ProofInscribed' AND addr=? "
                "UNION SELECT DISTINCT epoch FROM events WHERE contract='mining' AND name='ProofInscribed' AND addr2=?", (low, low))}
            claimed = {r[0] for r in db.execute(
                "SELECT DISTINCT epoch FROM events WHERE contract='mining' AND name='Claimed' AND addr=?", (low,))}
        g, L = self.cfg["genesis"], self.cfg["epochLength"]
        closed = [e for e in sorted(worked - claimed) if now >= g + (e + 1) * L + self.cfg["submissionGrace"]]  # epochEnd(e) + grace
        owed = self.batch([f.pendingReward(e, account) for e in closed])
        return {"account": account, "claimable": [{"epoch": e, "estimated": str(v)} for e, v in zip(closed, owed) if v > 0]}

    def market_view(self):
        out = {"orders": [], "trades": [], "listings": [], "bids": []}
        blk = self.w3.eth.get_block("latest")
        now, at = blk["timestamp"], max(0, blk["number"] - 3)
        if self.market:
            mf = self.market.functions
            count = mf.activeOrderCount().call(block_identifier=at)
            pages = self.batch([mf.activeOrders(off, ORDER_PAGE) for off in range(0, min(count, MAX_ORDERS), ORDER_PAGE)], block=at)
            seen = set()
            for ids, orders in pages:
                for i, o in zip(ids, orders):
                    if i in seen or (o[7] != 0 and o[7] <= now):  # expired orders cannot trade
                        continue
                    seen.add(i)
                    out["orders"].append({"id": i, "maker": o[0], "side": ["sell", "buy"][o[1]], "quote": o[2], "price": str(o[3]),
                                          "remaining": str(o[4]), "expiry": o[7]})
            out["ordersTotal"] = count
            out["ordersTruncated"] = count > MAX_ORDERS
        with self.db() as db:
            trades = ev_rows(db, EV_COLS + " WHERE contract='market' AND name='Trade' ORDER BY block DESC, log_index DESC LIMIT 200")
            # Trades carry only the order id: join the order's side and quote from OrderPlaced.
            want = {o["id"] for o in out["orders"]} | {t["id"] for t in trades}
            placed = {}
            for part in chunks(sorted(i for i in want if i < 2**63), 500):
                for e in ev_rows(db, EV_COLS + f" WHERE contract='market' AND name='OrderPlaced' AND item IN ({','.join('?' * len(part))})", part):
                    placed[e["id"]] = e
            for o in out["orders"]:
                o["amount"] = str(placed.get(o["id"], {}).get("amount", o["remaining"]))
            for i, t in enumerate(trades):
                o = placed.get(t["id"], {})
                # side 0 = maker sells PROOF, so the taker bought
                trades[i] = dict(t, quote=o.get("quote"), takerSide="buy" if o.get("side") == 0 else "sell" if o.get("side") == 1 else None)
            out["trades"] = trades
            # A listing is live if nothing for that lot came after it (by block AND log index: a lot can be
            # sold and relisted in one block) and it has not expired.
            listings = ev_rows(db, EV_COLS + " AS l WHERE contract='lotmarket' AND name='Listed' AND NOT EXISTS ("
                               " SELECT 1 FROM events x WHERE x.contract='lotmarket' AND x.name IN ('Listed', 'ListingCancelled', 'LotSold')"
                               " AND x.item=l.item AND (x.block > l.block OR (x.block = l.block AND x.log_index > l.log_index)))"
                               " ORDER BY block, log_index")
            out["listings"] = [e for e in listings if not (int(e.get("expiry") or 0) and int(e["expiry"]) <= now)]
            bids = []
            for b, li, tx, ts, a, filled in db.execute(
                    "SELECT block, log_index, tx, ts, args, (SELECT COUNT(*) FROM events f WHERE f.contract='lotmarket'"
                    " AND f.name='BidFilled' AND f.item=p.item) FROM events p WHERE p.contract='lotmarket' AND p.name='BidPlaced'"
                    " AND NOT EXISTS (SELECT 1 FROM events c WHERE c.contract='lotmarket' AND c.name='BidCancelled' AND c.item=p.item)"
                    " ORDER BY block, log_index"):
                e = {"block": b, "logIndex": li, "tx": tx, "ts": ts, **json.loads(a)}
                e["remaining"] = int(e["quantity"]) - filled
                if e["remaining"] > 0 and not (int(e.get("expiry") or 0) and int(e["expiry"]) <= now):
                    bids.append(e)
            out["bids"] = bids
            out["lotSales"] = ev_rows(db, EV_COLS + " WHERE contract='lotmarket' AND name='LotSold' ORDER BY block DESC, log_index DESC LIMIT 100")
        return out

    def anomalies(self):
        def compute():
            with self.db() as db:
                return analytics.anomalies(db, self.cfg["epochLength"], self.epoch_stats(db))
        return self.cached("anomalies", 15, compute)

    def gas_price_gwei(self) -> float:
        return self.cached("gasPrice", 30, lambda: self.w3.eth.gas_price) / 1e9

    def profitability(self, q):
        def num(key, default, lo=0.0, hi=1e12):
            raw = q.get(key, [None])[0]
            if raw is None or str(raw).strip() == "":
                return float(default)
            try:
                v = float(raw)
            except (TypeError, ValueError):
                raise BadRequest from None
            if not math.isfinite(v) or not lo <= v <= hi:
                raise BadRequest
            return v

        hashrate, power, kwh = num("hashrate_mhs", 47), num("power_w", 100, hi=1e7), num("kwh_usd", 0.10, hi=1e4)
        proof_usd, bnb_usd = num("proof_usd", 0.0), num("bnb_usd", 450, hi=1e9)
        subs = num("submissions_per_epoch", 2, lo=1.0, hi=1e6)
        net = self.cached("network", 10, self.network)
        cur = net["currentEpoch"] or 0
        halvings = min(255, cur // max(1, int(self.cfg["halvingInterval"])))
        tiers = [(float(t["hashrate"]), (int(t["reward"]) >> halvings) / 1e18) for t in self.cfg.get("tiers") or []]
        base = (int(self.cfg["initialEpochReward"]) >> halvings) / 1e18
        return analytics.profitability(hashrate, power, kwh, proof_usd,
                                       net["hashrateEstimate24"], int(net["currentEpochReward"] or self.cfg["initialEpochReward"]) / 1e18, self.cfg["epochLength"],
                                       subs, 1_100_000, self.gas_price_gwei(), bnb_usd,
                                       int(self.cfg.get("miningFeeBps") or 0), tiers=tiers, base_reward=base)


class RateLimiter:
    """Sliding one-minute window per client plus a global daily cap. Bounded memory."""

    def __init__(self, per_minute: int, per_day: int, max_clients: int = 10_000):
        self.per_minute, self.per_day, self.max_clients = per_minute, per_day, max_clients
        self.hits: dict[str, deque] = {}
        self.day, self.day_count = None, 0
        self.lock = threading.Lock()

    def allow(self, client: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self.lock:
            day = int(now // 86400)
            if day != self.day:
                self.day, self.day_count = day, 0
            if self.day_count >= self.per_day:
                return False
            q = self.hits.get(client)
            if q is None:
                if len(self.hits) >= self.max_clients:
                    for k in [k for k, v in self.hits.items() if not v or v[-1] <= now - 60]:
                        del self.hits[k]
                    if len(self.hits) >= self.max_clients:
                        return False
                q = self.hits[client] = deque()
            while q and q[0] <= now - 60:
                q.popleft()
            if len(q) >= self.per_minute:
                return False
            q.append(now)
            self.day_count += 1
            return True


def make_handler(api: Api, assistant, assist_per_minute: int | None = None, assist_per_day: int | None = None):
    limiter = RateLimiter(assist_per_minute or int(os.environ.get("PROOFMINT_ASSIST_PER_MINUTE", "10")),
                          assist_per_day or int(os.environ.get("PROOFMINT_ASSIST_PER_DAY", "2000")))
    rig_limiter = RateLimiter(20, 50_000)  # miner registrations: one per miner start
    security = (("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                ("Referrer-Policy", "strict-origin-when-cross-origin"),
                ("Content-Security-Policy", getattr(api, "csp", None) or csp_header(0)))

    class Handler(SimpleHTTPRequestHandler):
        timeout = 15  # per-connection socket timeout: slow or stalled clients cannot hold a thread

        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(WEB), **kw)

        def end_headers(self):
            for k, v in security:  # every response, including errors and JSON
                self.send_header(k, v)
            super().end_headers()

        def _gzip_ok(self):
            return "gzip" in self.headers.get("Accept-Encoding", "")

        def _send(self, status, body, ctype, cache, extra=(), compress=True):
            if compress and len(body) > 1024 and self._gzip_ok():
                body = gzip.compress(body, 6)
                extra = (*extra, ("Content-Encoding", "gzip"))
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", cache)
            self.send_header("Vary", "Accept-Encoding")
            for k, v in extra:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not getattr(self, "_head_only", False):
                self.wfile.write(body)

        def _json(self, obj, status=200, cors=True, extra=()):
            body = json.dumps(obj, default=str, allow_nan=False).encode()
            self._send(status, body, "application/json", "no-store",
                       ((("Access-Control-Allow-Origin", "*"),) if cors else ()) + tuple(extra))

        def _fail(self, exc: BaseException, cors=True):
            if isinstance(exc, BadRequest):
                return self._json({"error": "bad request"}, 400, cors)
            if isinstance(exc, NotFound):
                return self._json({"error": "not found"}, 404, cors)
            ident = secrets.token_hex(4)
            print(time.strftime("%H:%M:%S"), f"[{ident}] {self.command} {urlparse(self.path).path} failed", flush=True)
            traceback.print_exception(exc)
            return self._json({"error": "internal error", "id": ident}, 500, cors)

        def _static(self, path):
            """Serves web/ with gzip. Versioned vendor files are immutable; everything else revalidates."""
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            f = (WEB / rel).resolve()
            if WEB.resolve() not in f.parents or not f.is_file():
                return self._send(404, b"not found", "text/plain", "no-store")
            body = STATIC_CACHE.get(f)
            if body is None:
                body = STATIC_CACHE[f] = f.read_bytes()
            ctype = STATIC_TYPES.get(f.suffix, "application/octet-stream")
            cache = ("public, max-age=31536000, immutable" if rel.startswith(("vendor/", "fonts/"))
                     else "public, max-age=86400" if rel.startswith(("wallets/", "media/")) else "no-cache")
            extra = (("Accept-Ranges", "bytes"),)
            rng = self.headers.get("Range", "")
            if f.suffix in MEDIA and rng.startswith("bytes=") and "," not in rng:
                a, _, b = rng[6:].partition("-")
                try:
                    start, end = (int(a), int(b) if b else len(body) - 1) if a else (len(body) - int(b), len(body) - 1)
                except ValueError:
                    start, end = -1, -1
                if not (0 <= start <= end) or start >= len(body):
                    return self._send(416, b"", ctype, cache, (*extra, ("Content-Range", f"bytes */{len(body)}")), compress=False)
                end = min(end, start + MEDIA_CHUNK - 1, len(body) - 1)
                return self._send(206, memoryview(body)[start:end + 1], ctype, cache, (*extra, ("Content-Range", f"bytes {start}-{end}/{len(body)}")), compress=False)
            self._send(200, body, ctype, cache, extra, compress=f.suffix not in MEDIA)

        def log_message(self, *a):
            pass

        def _client(self) -> str:
            # Behind the platform proxy the client is the last X-Forwarded-For hop (the one the proxy added).
            fwd = [h.strip() for h in self.headers.get("X-Forwarded-For", "").split(",") if h.strip()]
            return fwd[-1] if fwd else self.client_address[0]

        def do_GET(self):
            u = urlparse(self.path)
            parts = [p for p in u.path.split("/") if p]
            if not parts or parts[0] != "api":
                try:
                    return self._static(u.path)
                except (*CLIENT_GONE, TimeoutError):  # the browser stopped reading (e.g. after video metadata)
                    return None
            try:
                q = parse_qs(u.query)
                lim = clamp_limit(q.get("limit", [None])[0])
                route = parts[1] if len(parts) > 1 else ""
                if route == "config":
                    return self._json(api.cfg)
                if route == "health":
                    return self._json(api.cached("health", 5, api.health))
                if route == "network":
                    return self._json(api.cached("network", 10, api.network))
                if route == "epochs" and len(parts) == 3:
                    n = parse_int(parts[2])
                    return self._json({"epoch": n, "proofs": api.proofs(10_000, epoch=n)})
                if route == "epochs":
                    return self._json(api.cached(f"epochs{lim}", 10, lambda: api.epochs(lim)))
                if route == "proofs":
                    return self._json(api.proofs(lim, q.get("miner", [None])[0]))
                if route == "miners" and len(parts) == 3:
                    return self._json(api.miner(parts[2]))
                if route == "miners":
                    return self._json(api.cached(f"miners{lim}", 10, lambda: api.miners(lim)))
                if route == "lots" and len(parts) == 3 and api.lots:
                    return self._json(api.lot(parts[2]))
                if route == "lots" and api.lots and "owner" in q:
                    return self._json(api.lots_owned(q["owner"][0]))
                if route == "balance" and len(parts) == 3:
                    return self._json(api.balance(parts[2]))
                if route == "claimable" and len(parts) == 3:
                    return self._json(api.claimable(parts[2]))
                if route == "market":
                    return self._json(api.cached("market", 2, api.market_view))
                if route == "anomalies":
                    return self._json(api.anomalies())
                if route == "profitability":
                    return self._json(api.profitability(q))
                return self._json({"error": "not found"}, 404)
            except CLIENT_GONE:
                return None  # the client went away mid-response
            except Exception as exc:
                return self._fail(exc)

        def do_HEAD(self):
            """Same status and headers as GET (type, length, caching, ranges, security headers), no body."""
            self._head_only = True
            try:
                self.do_GET()
            finally:
                self._head_only = False

        def do_POST(self):
            path = urlparse(self.path).path
            if path not in ("/api/assist", "/api/rigs"):
                return self._json({"error": "not found"}, 404, cors=False)
            try:
                raw = self.headers.get("Content-Length")
                if raw is None:
                    return self._json({"error": "length required"}, 411, cors=False)
                n = parse_int(raw.strip(), 0, 2**31)
                data = self.rfile.read(min(n, MAX_BODY)) if n else b""  # read first: early answers then arrive intact
                if n > MAX_BODY:
                    self.close_connection = True
                    return self._json({"error": "payload too large"}, 413, cors=False)
                origin = self.headers.get("Origin")
                if origin:  # browsers send Origin on POST: only this site may call the assistant
                    host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").lower()
                    if urlparse(origin).netloc.lower() != host:
                        return self._json({"error": "forbidden"}, 403, cors=False)
                if not (rig_limiter if path == "/api/rigs" else limiter).allow(self._client()):
                    return self._json({"error": "rate limited"}, 429, cors=False, extra=(("Retry-After", "60"),))
                try:
                    body = json.loads(data or b"{}")
                except ValueError:
                    raise BadRequest from None
                if not isinstance(body, dict):
                    raise BadRequest
                if path == "/api/rigs":
                    return self._json(api.register_rig(body), cors=False)
                return self._json(assistant(body, api), cors=False)
            except CLIENT_GONE:
                return None
            except Exception as exc:
                return self._fail(exc, cors=False)

        def do_OPTIONS(self):
            # Cross-origin reads of the public GET API are fine; cross-origin POSTs are not offered.
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Content-Length", "0")
            self.end_headers()

    return Handler


def main() -> None:
    from indexer.assistant import answer

    ap = argparse.ArgumentParser()
    ap.add_argument("--rpc", required=True)
    ap.add_argument("--system", required=True, type=Path)
    ap.add_argument("--db", default=str(ROOT / "proofmint-index.db"))
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    a = ap.parse_args()
    api = Api(a.rpc, json.loads(a.system.read_text()), a.db)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(api, answer))
    print(f"ProofMint API + web on http://{a.host}:{a.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
