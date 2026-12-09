"""ProofMint indexer: follows the chain at finalized blocks and stores every protocol event in SQLite.

    python -m indexer.indexer --rpc URL --system deployments/56-system.json --db proofmint.db [--logs-rpc URL,URL]

Every stored row carries its transaction hash, block and log index, so any API answer can be traced
back to on-chain data and re-checked with reference/audit.py.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from reference.audit import get_logs  # noqa: E402

ABI = ROOT / "miner/proofminer/abi"
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS events (
  contract TEXT, name TEXT, block INTEGER, log_index INTEGER, tx TEXT, ts INTEGER, args TEXT,
  PRIMARY KEY (block, log_index));
CREATE INDEX IF NOT EXISTS ev_name ON events(contract, name);
"""
# contract key -> (abi name, events to index)
CONTRACTS = {
    "mining": ("ProofMining", ["EpochOpened", "ProofInscribed", "Claimed", "MiningFee"]),
    "token": ("ProofToken", ["Transfer"]),
    "lots": ("MiningLots", ["Credited", "LotIssued", "Redeemed", "Withdrawn", "Transfer"]),
    "market": ("ProofMarket", ["OrderPlaced", "OrderClosed", "Trade"]),
    "lotmarket": ("LotMarket", ["Listed", "ListingCancelled", "LotSold", "BidPlaced", "BidCancelled", "BidFilled"]),
}
SYSTEM_KEYS = {"mining": "ProofMining", "token": "ProofToken", "lots": "MiningLots", "market": "ProofMarket", "lotmarket": "LotMarket"}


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


class Indexer:
    def __init__(self, rpc: str, system: dict, db_path: str, logs_rpcs: list[str], step: int, confirmations: int):
        self.w3 = web3(rpc)
        self.system = system
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.step, self.confirmations = step, confirmations
        log_w3s = [web3(u) for u in logs_rpcs] if logs_rpcs else [self.w3]
        self.contracts = {}
        for key, (abi_name, events) in CONTRACTS.items():
            addr = system.get(SYSTEM_KEYS[key])
            if not addr:
                continue
            abi = json.loads((ABI / f"{abi_name}.json").read_text())
            self.contracts[key] = [w.eth.contract(Web3.to_checksum_address(addr), abi=abi) for w in log_w3s], events
        self.block_ts: dict[int, int] = {}
        # A database belongs to one deployment: refuse to mix events from different contracts in it.
        ident = indexed_contracts(system)
        row = self.db.execute("SELECT v FROM meta WHERE k='contracts'").fetchone()
        if row and json.loads(row[0]) != ident:
            raise SystemExit(f"{db_path} was built for other contracts ({row[0]}); use a new database for this deployment")
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('contracts', ?)", (json.dumps(ident, sort_keys=True),))

    def last(self) -> int:
        row = self.db.execute("SELECT v FROM meta WHERE k='last_block'").fetchone()
        return int(row[0]) if row else int(self.system["block"]) - 1

    def ts(self, n: int) -> int:
        if n not in self.block_ts:
            self.block_ts[n] = self.w3.eth.get_block(n)["timestamp"]
        return self.block_ts[n]

    def safe_head(self) -> int:
        try:
            fin = self.w3.eth.get_block("finalized")["number"]
        except Exception:
            fin = self.w3.eth.block_number - self.confirmations
        return min(fin, self.w3.eth.block_number - self.confirmations) if self.confirmations else fin

    def sync_once(self) -> int:
        start, head = self.last() + 1, self.safe_head()
        if head < start:
            return 0
        head = min(head, start + 20 * self.step - 1)  # bounded batch per pass
        rows = []
        for key, (cs, events) in self.contracts.items():
            for name in events:
                for e in get_logs([getattr(c.events, name) for c in cs], start, head, self.step):
                    rows.append((key, name, e.blockNumber, e.logIndex, "0x" + bytes(e.transactionHash).hex().removeprefix("0x"),
                                 self.ts(e.blockNumber), json.dumps({k: jsonable(v) for k, v in e.args.items()})))
        with self.db:
            self.db.executemany("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?)", rows)
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('last_block', ?)", (str(head),))
        return len(rows)

    def run(self, interval: float) -> None:
        while True:
            try:
                n = self.sync_once()
                if n:
                    print(time.strftime("%H:%M:%S"), f"indexed {n} events up to block {self.last()}", flush=True)
            except Exception as exc:
                print(time.strftime("%H:%M:%S"), f"sync error (retrying): {exc}", flush=True)
            if self.last() >= self.safe_head():
                time.sleep(interval)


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
