"""ProofMint public API and web host.

    python -m indexer.api --rpc URL --system deployments/56-system.json --db proofmint-index.db --port 8080

Endpoints (JSON). Every list item carries its tx hash and block for on-chain traceability.
  GET  /api/config                      chain, contract addresses, emission parameters
  GET  /api/health                      indexer: contracts it follows, synced block vs chain head, event counts
  GET  /api/network                     current epoch, supply, lots, recent hashrate estimate
  GET  /api/epochs?limit=50             per-epoch work, proofs, miners, hashrate estimate
  GET  /api/epochs/<n>                  one epoch with all its proofs
  GET  /api/proofs?limit=50&miner=0x..  latest proofs ("inscriptions")
  GET  /api/miners?limit=50             leaderboard by work over the last 24 epochs
  GET  /api/miners/<addr>               dashboard: hashrate, earnings, rigs; proofs, claims, lots and balances
  GET  /api/lots/<id>                   lot provenance and history
  GET  /api/market                      open PROOF orders (live), recent trades, lot listings and bids
  GET  /api/anomalies                   monitoring alerts with thresholds
  GET  /api/profitability?hashrate_mhs=&power_w=&kwh_usd=&proof_usd=&bnb_usd=
  POST /api/assist  {"question": "...", "telemetry": {...}}   mining assistant
  /                                      web app (web/)
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sqlite3
import sys
import threading
import time
from collections import defaultdict
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from web3 import Web3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from indexer import analytics  # noqa: E402
from indexer.indexer import ABI, indexed_contracts, web3  # noqa: E402

WEB = ROOT / "web"
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
                ".woff2": "font/woff2", ".mp4": "video/mp4", ".jpg": "image/jpeg", ".webp": "image/webp", ".vtt": "text/vtt; charset=utf-8"}
MEDIA = {".mp4", ".jpg", ".webp", ".png"}  # already compressed: never gzip; video supports byte ranges (Safari requires them)
STATIC_CACHE: dict = {}  # web/ is part of the image, so file contents never change while the process runs


class Api:
    """Request handlers run on many threads. web3's batch mode is per instance and not thread-safe, so every
    thread gets its own Web3 connection and contract objects (`w3`, `mining`, `token`, `lots`, `market`)."""

    CONTRACTS = ("ProofMining", "ProofToken", "MiningLots", "ProofMarket", "LotMarket")

    def __init__(self, rpc: str, system: dict, db_path: str):
        self.rpc = rpc
        self.system = system
        self.db_path = db_path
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
        try:  # deployments before the mining fee have no fee getters
            self.cfg["miningFeeBps"], self.cfg["miningFeeRecipient"] = f.feeBps().call(), f.feeRecipient().call()
        except Exception:
            self.cfg["miningFeeBps"], self.cfg["miningFeeRecipient"] = 0, None
        try:  # participation-tiered emission (deployments before it have a fixed halving schedule)
            hs, rw = f.tiers().call()
            self.tiered = True
            self.cfg["tiers"] = [{"hashrate": h, "reward": str(x)} for h, x in zip(hs, rw)]
            self.cfg["maxSupply"] = str(f.maxSupply().call())
        except Exception:
            self.tiered = False
            self.cfg["tiers"] = []
        lot_market = self._tl().c.get("LotMarket")
        erc20 = json.loads((ABI / "ProofToken.json").read_text())
        self.cfg["takerFeeBps"] = self.market.functions.takerFeeBps().call() if self.market else 0
        self.cfg["lotTakerFeeBps"] = lot_market.functions.takerFeeBps().call() if lot_market else 0
        self.cfg["quoteDecimals"] = {a: self.w3.eth.contract(Web3.to_checksum_address(a), abi=erc20).functions.decimals().call()
                                     for a in self.cfg["quotes"].values()}
        self._cache: dict[str, tuple[float, object]] = {}
        self.lock = threading.Lock()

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

    def db(self):
        return sqlite3.connect(self.db_path)

    def health(self):
        """Indexer status: which contracts the database holds events for, how far it has synced, and event counts."""
        with self.db() as db:
            meta = dict(db.execute("SELECT k, v FROM meta").fetchall())
            counts = db.execute("SELECT contract, name, COUNT(*), MAX(block) FROM events GROUP BY contract, name").fetchall()
        head = self.w3.eth.block_number
        indexed_to = int(meta["last_block"]) if "last_block" in meta else None
        expected = indexed_contracts(self.system)
        held = json.loads(meta["contracts"]) if "contracts" in meta else None
        lag = head - indexed_to if indexed_to is not None else None
        return {"ok": held == expected and lag is not None and lag < 1200, "chainId": self.cfg["chainId"],
                "contracts": expected, "databaseContracts": held, "contractsMatch": held == expected,
                "chainHead": head, "indexedTo": indexed_to, "lagBlocks": lag, "deployBlock": self.system.get("block"),
                "events": {f"{c}.{n}": {"count": k, "lastBlock": b} for c, n, k, b in counts}}

    def cached(self, key: str, ttl: float, fn):
        with self.lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
        val = fn()
        with self.lock:
            self._cache[key] = (time.time(), val)
        return val

    # -- handlers ----------------------------------------------------------------------------------------
    def batch(self, calls):
        """Runs contract calls as one JSON-RPC batch (one round trip instead of one per call)."""
        if not calls:
            return []
        with self.w3.batch_requests() as b:
            for c in calls:
                b.add(c)
            return list(b.execute())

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
            elif last_opened != cur:
                reward = nxt  # not opened yet: what it will get when it opens
            extra = {"nextEpochReward": str(nxt), "measuredHashrate": measured, "emissionAssigned": str(assigned)}
        reward = None if reward is None else str(reward)
        with self.db() as db:
            stats = analytics.epoch_stats(db, L)
        recent = [stats[e]["hashrate_est"] for e in sorted(stats)[-24:] if stats[e]["work"]]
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
                print(time.strftime("%H:%M:%S"), f"network refresh failed: {exc}", flush=True)
            time.sleep(interval)

    def epochs(self, limit: int):
        with self.db() as db:
            stats = analytics.epoch_stats(db, self.cfg["epochLength"])
        out = []
        for e in sorted(stats, reverse=True)[:limit]:
            s = stats[e]
            out.append({"epoch": e, "work": str(s["work"]), "proofs": s["proofs"], "miners": len(s["miners"]),
                        "hashrateEstimate": s["hashrate_est"], "opened": s.get("opened")})
        return out

    def proofs(self, limit: int, miner: str | None = None, epoch: int | None = None):
        with self.db() as db:
            ps = list(analytics.rows(db, "mining", "ProofInscribed"))
        if miner:
            ps = [p for p in ps if p["beneficiary"].lower() == miner.lower()]
        if epoch is not None:
            ps = [p for p in ps if p["epoch"] == epoch]
        return ps[::-1][:limit]

    def miners(self, limit: int):
        with self.db() as db:
            stats = analytics.epoch_stats(db, self.cfg["epochLength"])
        work = defaultdict(int)
        for e in sorted(stats)[-24:]:
            for m, w in stats[e]["miners"].items():
                work[m] += w
        total = sum(work.values()) or 1
        return [{"miner": m, "work": str(w), "share": w / total} for m, w in sorted(work.items(), key=lambda kv: -kv[1])[:limit]]

    def miner(self, addr: str):
        addr = Web3.to_checksum_address(addr)
        g, L = self.cfg["genesis"], self.cfg["epochLength"]
        with self.db() as db:
            mine = [p for p in analytics.rows(db, "mining", "ProofInscribed") if p["beneficiary"] == addr]
            stats = analytics.epoch_stats(db, L)
            claims = [c for c in analytics.rows(db, "mining", "Claimed") if c["account"] == addr]
            lots_ev = sorted([dict(e, event=n) for n in ("Credited", "LotIssued", "Withdrawn") for e in analytics.rows(db, "lots", n)
                              if addr in (e.get("account"), e.get("miner"))], key=lambda e: (e["block"], e["logIndex"])) if self.lots else []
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
        return out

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
        lf = self.lots.functions
        info = lf.lotInfo(lot_id).call()
        with self.db() as db:
            hist = [e for n in ("LotIssued", "Redeemed", "Transfer") for e in analytics.rows(db, "lots", n)
                    if e.get("id") == lot_id or e.get("tokenId") == lot_id]
        owner = None
        try:
            owner = lf.ownerOf(lot_id).call()
        except Exception:
            pass
        return {"id": lot_id, "miner": info[0], "issuedAt": info[1], "entitlementStart": str(info[2]),
                "lotSize": self.cfg["lotSize"], "owner": owner, "redeemed": lf.isRedeemed(lot_id).call(),
                "history": sorted(hist, key=lambda e: (e["block"], e["logIndex"]))}

    def lots_owned(self, owner: str):
        """Current lots of `owner`, reconstructed from indexed ERC-721 Transfer events (and checked live)."""
        owner = Web3.to_checksum_address(owner)
        holders = {}
        with self.db() as db:
            for e in analytics.rows(db, "lots", "Transfer"):
                holders[int(e["tokenId"])] = e["to"]
        ids = sorted(i for i, h in holders.items() if h == owner)
        live = []
        for i in ids:
            try:
                if self.lots.functions.ownerOf(i).call() == owner:
                    live.append(i)
            except Exception:
                pass
        return {"owner": owner, "lots": live, "lotSize": self.cfg["lotSize"]}

    def claimable(self, account: str):
        """Epochs where `account` has work, the window has closed and nothing was claimed yet."""
        account = Web3.to_checksum_address(account)
        f = self.mining.functions
        now = self.w3.eth.get_block("latest")["timestamp"]
        with self.db() as db:
            epochs = sorted({p["epoch"] for p in analytics.rows(db, "mining", "ProofInscribed")
                             if account in (p["beneficiary"], p["submitter"])})
        g, L = self.cfg["genesis"], self.cfg["epochLength"]
        closed = [e for e in epochs if now >= g + (e + 1) * L + self.cfg["submissionGrace"]]  # epochEnd(e) + grace
        r = self.batch([c for e in closed for c in (f.claimed(e, account), f.workOf(e, account))])
        open_ = [e for k, e in enumerate(closed) if not r[2 * k] and r[2 * k + 1] > 0]
        rewards = self.batch([f.pendingReward(e, account) for e in open_])
        return {"account": account, "claimable": [{"epoch": e, "estimated": str(v)} for e, v in zip(open_, rewards)]}

    def market_view(self):
        out = {"orders": [], "trades": [], "listings": [], "bids": []}
        if self.market:
            ids, orders = self.market.functions.activeOrders(0, 500).call()
            out["orders"] = [{"id": i, "maker": o[0], "side": ["sell", "buy"][o[1]], "quote": o[2], "price": str(o[3]),
                              "remaining": str(o[4]), "expiry": o[7]} for i, o in zip(ids, orders)]
        with self.db() as db:
            # Trades carry only the order id: join the order's side and quote from OrderPlaced.
            placed = {e["id"]: e for e in analytics.rows(db, "market", "OrderPlaced")}
            for o in out["orders"]:
                o["amount"] = str(placed.get(o["id"], {}).get("amount", o["remaining"]))
            trades = []
            for t in list(analytics.rows(db, "market", "Trade"))[::-1][:200]:
                o = placed.get(t["id"], {})
                # side 0 = maker sells PROOF, so the taker bought
                trades.append(dict(t, quote=o.get("quote"), takerSide="buy" if o.get("side") == 0 else "sell" if o.get("side") == 1 else None))
            out["trades"] = trades
            listed = {e["lotId"]: e for e in analytics.rows(db, "lotmarket", "Listed")}
            for n in ("ListingCancelled", "LotSold"):
                for e in analytics.rows(db, "lotmarket", n):
                    if listed.get(e["lotId"], {}).get("block", -1) <= e["block"]:
                        listed.pop(e["lotId"], None)
            out["listings"] = list(listed.values())
            bids = {e["bidId"]: dict(e, remaining=int(e["quantity"])) for e in analytics.rows(db, "lotmarket", "BidPlaced")}
            for e in analytics.rows(db, "lotmarket", "BidFilled"):
                if e["bidId"] in bids:
                    bids[e["bidId"]]["remaining"] -= 1
            for e in analytics.rows(db, "lotmarket", "BidCancelled"):
                bids.pop(e["bidId"], None)
            out["bids"] = [b for b in bids.values() if b["remaining"] > 0]
            out["lotSales"] = list(analytics.rows(db, "lotmarket", "LotSold"))[::-1][:100]
        return out

    def profitability(self, q):
        g = lambda k, d: float(q.get(k, [d])[0])
        net = self.cached("network", 10, self.network)
        f = self.mining.functions
        cur = net["currentEpoch"] or 0
        return analytics.profitability(g("hashrate_mhs", 47), g("power_w", 100), g("kwh_usd", 0.10), g("proof_usd", 0.0),
                                       net["hashrateEstimate24"], int(net["currentEpochReward"] or self.cfg["initialEpochReward"]) / 1e18, self.cfg["epochLength"],
                                       g("submissions_per_epoch", 2), 1_100_000, self.w3.eth.gas_price / 1e9, g("bnb_usd", 450),
                                       int(self.cfg.get("miningFeeBps") or 0))


def make_handler(api: Api, assistant):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(WEB), **kw)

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
            self.wfile.write(body)

        def _json(self, obj, status=200):
            self._send(status, json.dumps(obj, default=str).encode(), "application/json", "no-store",
                       (("Access-Control-Allow-Origin", "*"),))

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
            extra = (("X-Content-Type-Options", "nosniff"), ("Accept-Ranges", "bytes"))
            rng = self.headers.get("Range", "")
            if f.suffix in MEDIA and rng.startswith("bytes=") and "," not in rng:
                a, _, b = rng[6:].partition("-")
                try:
                    start, end = (int(a), int(b) if b else len(body) - 1) if a else (len(body) - int(b), len(body) - 1)
                except ValueError:
                    start, end = -1, -1
                if not (0 <= start <= end) or start >= len(body):
                    return self._send(416, b"", ctype, cache, (*extra, ("Content-Range", f"bytes */{len(body)}")), compress=False)
                end = min(end, len(body) - 1)
                return self._send(206, body[start:end + 1], ctype, cache, (*extra, ("Content-Range", f"bytes {start}-{end}/{len(body)}")), compress=False)
            self._send(200, body, ctype, cache, extra, compress=f.suffix not in MEDIA)

        def log_message(self, *a):
            pass

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            parts = [p for p in u.path.split("/") if p]
            if not parts or parts[0] != "api":
                return self._static(u.path)
            try:
                lim = int(q.get("limit", [50])[0])
                route = parts[1] if len(parts) > 1 else ""
                if route == "config":
                    return self._json(api.cfg)
                if route == "health":
                    return self._json(api.cached("health", 5, api.health))
                if route == "network":
                    return self._json(api.cached("network", 10, api.network))
                if route == "epochs" and len(parts) == 3:
                    return self._json({"epoch": int(parts[2]), "proofs": api.proofs(10_000, epoch=int(parts[2]))})
                if route == "epochs":
                    return self._json(api.cached(f"epochs{lim}", 10, lambda: api.epochs(lim)))
                if route == "proofs":
                    return self._json(api.proofs(lim, q.get("miner", [None])[0]))
                if route == "miners" and len(parts) == 3:
                    return self._json(api.miner(parts[2]))
                if route == "miners":
                    return self._json(api.cached(f"miners{lim}", 10, lambda: api.miners(lim)))
                if route == "lots" and len(parts) == 3 and api.lots:
                    return self._json(api.lot(int(parts[2])))
                if route == "lots" and api.lots and "owner" in q:
                    return self._json(api.lots_owned(q["owner"][0]))
                if route == "claimable" and len(parts) == 3:
                    return self._json(api.claimable(parts[2]))
                if route == "market":
                    return self._json(api.cached("market", 2, api.market_view))
                if route == "anomalies":
                    with api.db() as db:
                        return self._json(analytics.anomalies(db, api.cfg["epochLength"]))
                if route == "profitability":
                    return self._json(api.profitability(q))
                return self._json({"error": "not found"}, 404)
            except Exception as exc:
                return self._json({"error": str(exc)[:300]}, 500)

        def do_POST(self):
            if urlparse(self.path).path != "/api/assist":
                return self._json({"error": "not found"}, 404)
            try:
                n = min(int(self.headers.get("Content-Length", 0)), 20_000)
                body = json.loads(self.rfile.read(n) or b"{}")
                return self._json(assistant(body, api))
            except Exception as exc:
                return self._json({"error": str(exc)[:300]}, 500)

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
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
