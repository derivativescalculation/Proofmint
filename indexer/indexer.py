"""ProofMint indexer: follows the chain at finalized blocks and stores every protocol event in SQLite.

    python -m indexer.indexer --rpc URL --system deployments/56-system.json --db proofmint.db [--logs-rpc URL,URL]

Every stored row carries its transaction hash, block and log index, so any API answer can be traced
back to on-chain data and re-checked with reference/audit.py.

Besides the raw event (`args`, JSON), each row has derived, indexed columns so the API can answer with
indexed SQL instead of decoding every event: `epoch`, `addr` (the account the event is about, lower case),
`addr2` (the counterparty: submitter, sender, taker, buyer) and `item` (lot, order or bid id).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import threading
import time
from pathlib import Path

from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from reference.audit import get_logs  # noqa: E402

ABI = ROOT / "miner/proofminer/abi"
SCHEMA_VERSION = 2
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS events (
  contract TEXT, name TEXT, block INTEGER, log_index INTEGER, tx TEXT, ts INTEGER, args TEXT,
  epoch INTEGER, addr TEXT, addr2 TEXT, item INTEGER,
  PRIMARY KEY (block, log_index));
CREATE INDEX IF NOT EXISTS ev_name ON events(contract, name);
"""
DERIVED = (("epoch", "INTEGER"), ("addr", "TEXT"), ("addr2", "TEXT"), ("item", "INTEGER"))
INDEXES = """
CREATE INDEX IF NOT EXISTS ev_pos ON events(contract, name, block, log_index);
CREATE INDEX IF NOT EXISTS ev_epoch ON events(contract, name, epoch);
CREATE INDEX IF NOT EXISTS ev_addr ON events(contract, name, addr);
CREATE INDEX IF NOT EXISTS ev_addr2 ON events(contract, name, addr2);
CREATE INDEX IF NOT EXISTS ev_item ON events(contract, name, item);
"""
# Which event argument fills each derived column (first match wins).
ADDR_KEYS = ("beneficiary", "account", "miner", "owner", "maker", "seller", "bidder", "to")
ADDR2_KEYS = ("submitter", "from", "taker", "buyer")
ITEM_KEYS = ("bidId", "lotId", "tokenId", "id")
# contract key -> (abi name, events to index)
CONTRACTS = {
    "mining": ("ProofMining", ["EpochOpened", "ProofInscribed", "Claimed", "MiningFee"]),
    "token": ("ProofToken", ["Transfer"]),
    "lots": ("MiningLots", ["Credited", "LotIssued", "Redeemed", "Withdrawn", "Transfer"]),
    "market": ("ProofMarket", ["OrderPlaced", "OrderClosed", "Trade"]),
    "lotmarket": ("LotMarket", ["Listed", "ListingCancelled", "LotSold", "BidPlaced", "BidCancelled", "BidFilled"]),
}
SYSTEM_KEYS = {"mining": "ProofMining", "token": "ProofToken", "lots": "MiningLots", "market": "ProofMarket", "lotmarket": "LotMarket"}
MIN_BACKOFF, MAX_BACKOFF = 1.0, 60.0  # seconds; module-level so tests can shorten them


def indexed_contracts(system: dict) -> dict:
    return {key: Web3.to_checksum_address(system[name]) for key, name in SYSTEM_KEYS.items() if system.get(name)}


def web3(url: str) -> Web3:
    w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 60}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
    return w3


def jsonable(v):
    if isinstance(v, (bytes, bytearray)):
        return "0x" + bytes(v).hex()
    if isinstance(v, int) and abs(v) > 2**53:
        return str(v)
    return v


def _small_int(v):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if 0 <= n < 2**63 else None


def derived(args: dict) -> tuple:
    """(epoch, addr, addr2, item) for one decoded event's arguments."""
    pick = lambda keys: next((args[k] for k in keys if args.get(k) is not None), None)
    a, a2 = pick(ADDR_KEYS), pick(ADDR2_KEYS)
    return (_small_int(args.get("epoch")), a.lower() if isinstance(a, str) else None,
            a2.lower() if isinstance(a2, str) else None, _small_int(pick(ITEM_KEYS)))


def connect(db_path: str, timeout: float = 30.0) -> sqlite3.Connection:
    """Read-write connection in WAL mode (readers never block the writer and vice versa)."""
    db = sqlite3.connect(db_path, timeout=timeout, check_same_thread=False)
    db.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    return db


def schema_version(db: sqlite3.Connection) -> int:
    try:
        row = db.execute("SELECT v FROM meta WHERE k='schema'").fetchone()
    except sqlite3.OperationalError:
        return 0
    return int(row[0]) if row else 0


def init_db(db: sqlite3.Connection) -> None:
    """Creates the schema, or migrates an older database: adds the derived columns and their indexes and
    backfills them from each row's `args` JSON. Idempotent."""
    db.executescript(SCHEMA)
    cols = {r[1] for r in db.execute("PRAGMA table_info(events)")}
    with db:
        for col, typ in DERIVED:
            if col not in cols:
                db.execute(f"ALTER TABLE events ADD COLUMN {col} {typ}")
    db.executescript(INDEXES)
    if schema_version(db) >= SCHEMA_VERSION:
        return
    last = 0
    while True:
        chunk = db.execute("SELECT rowid, args FROM events WHERE rowid > ? ORDER BY rowid LIMIT 5000", (last,)).fetchall()
        if not chunk:
            break
        with db:
            db.executemany("UPDATE events SET epoch=?, addr=?, addr2=?, item=? WHERE rowid=?",
                           [(*derived(json.loads(args)), rowid) for rowid, args in chunk])
        last = chunk[-1][0]
    with db:
        db.execute("INSERT OR REPLACE INTO meta VALUES ('schema', ?)", (str(SCHEMA_VERSION),))


class SkipPass(Exception):
    """This pass cannot run safely (for example, the finalized block is unknown); retry later."""


class Indexer:
    def __init__(self, rpc: str, system: dict, db_path: str, logs_rpcs: list[str], step: int, confirmations: int):
        self.w3 = web3(rpc)
        self.system = system
        self.db = connect(db_path)
        init_db(self.db)
        self.step, self.confirmations = step, confirmations
        self.log_w3s = [web3(u) for u in logs_rpcs] if logs_rpcs else [self.w3]
        self.contracts = {}
        for key, (abi_name, events) in CONTRACTS.items():
            addr = system.get(SYSTEM_KEYS[key])
            if not addr:
                continue
            abi = json.loads((ABI / f"{abi_name}.json").read_text())
            self.contracts[key] = [w.eth.contract(Web3.to_checksum_address(addr), abi=abi) for w in self.log_w3s], events
        self.block_ts: dict[int, int] = {}
        # A database belongs to one deployment: refuse to mix events from different contracts in it.
        ident = indexed_contracts(system)
        row = self.db.execute("SELECT v FROM meta WHERE k='contracts'").fetchone()
        if row and json.loads(row[0]) != ident:
            raise SystemExit(f"{db_path} was built for other contracts ({row[0]}); use a new database for this deployment")
        if not row and (self.db.execute("SELECT 1 FROM events LIMIT 1").fetchone()
                        or self.db.execute("SELECT 1 FROM meta WHERE k='last_block'").fetchone()):
            raise SystemExit(f"{db_path} holds data from an unknown deployment; use a new database for this deployment")
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('contracts', ?)", (json.dumps(ident, sort_keys=True),))
        # Liveness, read by the watchdog (serve.py) and /api/health
        self.indexed_to = self.last()
        self.caught_up = False
        self.last_ok = 0.0
        self.last_error: str | None = None
        self.heartbeat = time.monotonic()  # set on every loop pass, success or failure (read by the watchdog)
        self._sync_written = 0.0

    def last(self) -> int:
        row = self.db.execute("SELECT v FROM meta WHERE k='last_block'").fetchone()
        return int(row[0]) if row else int(self.system["block"]) - 1

    def ts(self, n: int) -> int:
        if n not in self.block_ts:
            if len(self.block_ts) > 50_000:
                self.block_ts.clear()
            self.block_ts[n] = self.w3.eth.get_block(n)["timestamp"]
        return self.block_ts[n]

    def safe_head(self) -> int:
        """Highest block safe to index: the finalized block (and `confirmations` below head, if set).
        Without a finalized block and without confirmations there is no reorg protection, so the pass is skipped."""
        try:
            fin = self.w3.eth.get_block("finalized")["number"]
        except Exception as exc:
            if not self.confirmations:
                raise SkipPass(f"finalized block unavailable ({type(exc).__name__}); skipping this pass") from None
            fin = None
        if self.confirmations:
            deep = self.w3.eth.block_number - self.confirmations
            fin = deep if fin is None else min(fin, deep)
        return fin

    def _log_heads(self) -> dict[int, int]:
        """Head of each eth_getLogs endpoint that answers (index into self.log_w3s -> block number)."""
        heads = {}
        for i, w in enumerate(self.log_w3s):
            try:
                heads[i] = w.eth.block_number
            except Exception:
                pass
        if not heads:
            raise SkipPass("no eth_getLogs endpoint answered")
        return heads

    def sync_once(self) -> int:
        start, safe = self.last() + 1, self.safe_head()
        if safe < start:
            self.caught_up = True
            self._mark_ok(start - 1)
            return 0
        heads = self._log_heads()
        # Never ask a logs endpoint for blocks it has not seen: some reject them (-32602), some return nothing.
        head = min(safe, max(heads.values()), start + 20 * self.step - 1)  # bounded batch per pass
        if head < start:  # the logs endpoints lag the finalized block: wait for them
            self.caught_up = True
            return 0
        usable = [i for i, h in heads.items() if h >= head]
        rows = []
        for key, (cs, events) in self.contracts.items():
            cs = [cs[i] for i in usable]
            for name in events:
                for e in get_logs([getattr(c.events, name) for c in cs], start, head, self.step):
                    args = {k: jsonable(v) for k, v in e.args.items()}
                    rows.append((key, name, e.blockNumber, e.logIndex, "0x" + bytes(e.transactionHash).hex().removeprefix("0x"),
                                 self.ts(e.blockNumber), json.dumps(args), *derived(args)))
        with self.db:
            self.db.executemany("INSERT OR IGNORE INTO events (contract, name, block, log_index, tx, ts, args, epoch, addr, addr2, item) "
                                "VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('last_block', ?)", (str(head),))
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('last_sync_at', ?)", (str(int(time.time())),))
        self._sync_written = time.time()
        self.caught_up = head >= min(safe, max(heads.values()))
        self._mark_ok(head)
        return len(rows)

    def _mark_ok(self, indexed_to: int) -> None:
        self.indexed_to = indexed_to
        self.last_ok = time.time()
        self.last_error = None
        if time.time() - self._sync_written > 60:  # caught up: record liveness for /api/health about once a minute
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO meta VALUES ('last_sync_at', ?)", (str(int(time.time())),))
            self._sync_written = time.time()

    def run(self, interval: float, stop: threading.Event | None = None) -> None:
        """Runs until `stop` is set (forever by default). Every failure (RPC down, rate limits, a lagging logs
        endpoint) backs off exponentially up to MAX_BACKOFF and retries; nothing escapes the loop."""
        backoff = 0.0
        stop = stop or threading.Event()
        while not stop.is_set():
            self.heartbeat = time.monotonic()
            try:
                n = self.sync_once()
                if n:
                    print(time.strftime("%H:%M:%S"), f"indexed {n} events up to block {self.indexed_to}", flush=True)
                backoff = 0.0
                delay = interval if self.caught_up else 0.0
            except Exception as exc:  # noqa: BLE001 - the loop must survive anything
                backoff = min(MAX_BACKOFF, max(MIN_BACKOFF, backoff * 2, interval))
                delay = backoff
                self.last_error = f"{type(exc).__name__}"
                print(time.strftime("%H:%M:%S"), f"sync error (retrying in {delay:.0f}s): {type(exc).__name__}: {str(exc)[:200]}", flush=True)
            if delay:
                stop.wait(delay)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rpc", required=True)
    ap.add_argument("--system", required=True, type=Path)
    ap.add_argument("--db", default=str(ROOT / "proofmint-index.db"))
    ap.add_argument("--logs-rpc", default="", help="comma-separated eth_getLogs endpoints (BSC mainnet: tatum, 1rpc)")
    ap.add_argument("--step", type=int, default=25)
    ap.add_argument("--confirmations", type=int, default=0)
    ap.add_argument("--interval", type=float, default=5)
    a = ap.parse_args()
    Indexer(a.rpc, json.loads(a.system.read_text()), a.db, [u for u in a.logs_rpc.split(",") if u], a.step, a.confirmations).run(a.interval)


if __name__ == "__main__":
    main()
