"""ProofMint mining pool server (Stratum-style JSON lines over TCP).

    python -m pool.server --rpc URL --contract 0xProofMining --payout 0xPoolPayout --port 3333 --fee-bps 100

Trust model: the pool cannot mint and cannot fake work.
  - Every share is checked by recomputing its Autolykos v2 hit with the reference implementation.
  - Shares that also meet the pool's on-chain difficulty are submitted to ProofMining as real proofs
    for the pool's beneficiary (the PoolPayout contract), where the contract verifies them again.
  - After an epoch settles, the pool claims, pulls its reward from MiningLots into PoolPayout, and
    publishes a Merkle root of payouts (operator fee included as a normal leaf) together with the hash of
    the full share log. Every logged share can be re-verified, and miners claim their own leaves.

Messages (one JSON object per line):
  -> {"id":1,"method":"subscribe","params":{"payout":"0x..","worker":"rig1"}}
  <- {"id":1,"result":{"worker_id":7,"nonce_prefix":7}}           nonces must carry worker_id in bits 48-63
  <- {"method":"job","params":{"epoch":12,"header":"0x..","table_size":67108864,"share_difficulty":"..."}}
  -> {"id":2,"method":"share","params":{"epoch":12,"nonce":"123"}}
  <- {"id":2,"result":{"accepted":true}}   or   {"id":2,"error":"duplicate share"}
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from web3 import Web3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "miner"))

from proofminer.chain import Chain  # noqa: E402
from proofminer.keyenv import load_key  # noqa: E402
from reference.autolykos2 import hit as ref_hit  # noqa: E402
from reference.protocol import MAX_UINT256  # noqa: E402

from . import merkle  # noqa: E402

PREFIX_SHIFT = 48
SHARE_TARGET_SECONDS = 15.0


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


@dataclass
class Worker:
    wid: int
    payout: str
    name: str
    writer: asyncio.StreamWriter
    difficulty: int
    shares: int = 0
    last_retarget: float = field(default_factory=time.time)
    shares_since: int = 0


@dataclass
class EpochBook:
    work: dict = field(default_factory=lambda: defaultdict(int))      # payout -> share difficulty sum
    seen: set = field(default_factory=set)                           # nonces
    log_path: Path | None = None
    chain_proofs: int = 0


class Pool:
    def __init__(self, chain: Chain, payout: str, fee_bps: int, operator: str, data_dir: Path,
                 start_difficulty: int, chain_submissions_per_epoch: float):
        self.chain, self.payout, self.fee_bps, self.operator = chain, Web3.to_checksum_address(payout), fee_bps, operator
        self.data = data_dir
        self.data.mkdir(parents=True, exist_ok=True)
        self.start_difficulty = start_difficulty
        self.chain_spe = chain_submissions_per_epoch
        self.workers: dict[int, Worker] = {}
        self.next_wid = 1
        self.books: dict[int, EpochBook] = defaultdict(EpochBook)
        self.job = None
        self.lock = threading.Lock()
        self.stats = {"shares": 0, "rejected": 0, "chain_submitted": 0, "chain_accepted": 0}

    # -- jobs ------------------------------------------------------------------------------------------
    def pool_hashrate(self) -> float:
        return sum(w.difficulty / SHARE_TARGET_SECONDS for w in self.workers.values())

    def chain_difficulty(self) -> int:
        d = int(self.pool_hashrate() * self.chain.epoch_length / self.chain_spe)
        return max(d, self.job.min_difficulty if self.job else 1, 1)

    async def refresh_job(self) -> None:
        while True:
            try:
                cur = self.chain.current_epoch()
                if cur >= 0 and (not self.chain.started() or cur > self.chain.last_opened()):
                    await asyncio.to_thread(self.chain.open_epoch)
                jobs = await asyncio.to_thread(self.chain.job_snapshot, [self.payout], 0)
                if jobs:
                    j = jobs[self.payout]
                    if self.job is None or j.epoch != self.job.epoch:
                        self.job = j
                        self.job_difficulty = self.chain_difficulty()  # fixed for the epoch: it is part of the header
                        self.job_header = j.header(self.job_difficulty)
                        book = self.books[j.epoch]
                        book.log_path = self.data / f"shares-epoch-{j.epoch}.jsonl"
                        log(f"epoch {j.epoch}: new job, d={self.job_difficulty:,}, header {self.job_header.hex()[:16]}..")
                        for w in list(self.workers.values()):
                            await self.send_job(w)
                    else:
                        self.job.min_difficulty = j.min_difficulty
            except Exception as exc:
                log(f"job refresh failed: {exc}")
            await asyncio.sleep(5)

    async def send_job(self, w: Worker) -> None:
        if not self.job:
            return
        msg = {"method": "job", "params": {"epoch": self.job.epoch, "header": "0x" + self.job_header.hex(),
                                           "table_size": self.chain.table_size, "share_difficulty": str(w.difficulty)}}
        w.writer.write((json.dumps(msg) + "\n").encode())
        await w.writer.drain()

    # -- shares ----------------------------------------------------------------------------------------
    def check_share(self, w: Worker, epoch: int, nonce: int) -> str | None:
        job = self.job
        if job is None or epoch != job.epoch:
            return "stale share (not the current epoch)"
        if nonce >> PREFIX_SHIFT != w.wid:
            return "nonce outside this worker's range"
        book = self.books[epoch]
        if nonce in book.seen:
            return "duplicate share"
        h = ref_hit(self.job_header, nonce.to_bytes(8, "big"), epoch, self.chain.table_size)
        if h >= MAX_UINT256 // w.difficulty:
            return "share does not meet its difficulty"
        book.seen.add(nonce)
        book.work[w.payout] += w.difficulty
        rec = {"payout": w.payout, "worker": w.name, "nonce": str(nonce), "difficulty": str(w.difficulty), "hit": hex(h)}
        with open(book.log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        d_chain = self.job_difficulty
        if h < MAX_UINT256 // d_chain:
            threading.Thread(target=self.submit_chain, args=(job, nonce, d_chain), daemon=True).start()
        return None

    def submit_chain(self, job, nonce: int, d: int) -> None:
        self.stats["chain_submitted"] += 1
        try:
            rc = self.chain.submit(job.epoch, self.payout, 0, nonce, d)
            if rc["status"] == 1:
                self.stats["chain_accepted"] += 1
                self.books[job.epoch].chain_proofs += 1
                log(f"  on-chain proof accepted: epoch {job.epoch} d={d:,} gas {rc['gasUsed']:,}")
        except Exception as exc:
            log(f"  on-chain submission failed: {exc}")

    def retarget(self, w: Worker) -> None:
        elapsed = time.time() - w.last_retarget
        if w.shares_since >= 8 or elapsed > 4 * SHARE_TARGET_SECONDS:
            rate = w.shares_since * w.difficulty / max(elapsed, 1e-6)  # hashes per second
            new = int(max(rate * SHARE_TARGET_SECONDS, 1))
            w.difficulty = max(min(new, w.difficulty * 4), max(w.difficulty // 4, 1))
            w.last_retarget, w.shares_since = time.time(), 0

    # -- settlement ------------------------------------------------------------------------------------
    def settle(self, epoch: int, payout_contract) -> dict | None:
        """Claims the pool's reward for a finalized epoch and publishes the Merkle distribution."""
        book = self.books.get(epoch)
        if not book or not book.work or book.chain_proofs == 0:
            return None
        chain = self.chain
        rc = chain.claim_many([epoch], self.payout)
        if chain.lots is not None:
            before = chain.token.functions.balanceOf(self.payout).call()
            chain._send(payout_contract.functions.pullFromLots(), 200_000)
            reward = chain.token.functions.balanceOf(self.payout).call() - before
        else:
            reward = sum(l.args.amount for l in chain.mining.events.Claimed().process_receipt(rc))
        fee = reward * self.fee_bps // 10_000
        distributable = reward - fee
        total_work = sum(book.work.values())
        payouts = {a: distributable * w // total_work for a, w in book.work.items()}
        payouts[self.operator] = payouts.get(self.operator, 0) + fee
        root, proofs = merkle.build(payouts)
        total = sum(payouts.values())
        log_bytes = book.log_path.read_bytes() if book.log_path and book.log_path.exists() else b""
        log_hash = hashlib.sha256(log_bytes).digest()
        uri = f"shares-epoch-{epoch}.jsonl"
        chain._send(payout_contract.functions.publish(epoch, root, total, log_hash, uri), 400_000)
        round_id = payout_contract.functions.roundCount().call() - 1
        dist = {"epoch": epoch, "round": round_id, "root": "0x" + root.hex(), "reward": str(reward), "fee": str(fee),
                "total": str(total), "shareLogSha256": "0x" + log_hash.hex(), "shareLog": uri,
                "payouts": {a: {"amount": str(v), "proof": ["0x" + p.hex() for p in proofs.get(a, [])]}
                            for a, v in payouts.items() if v > 0}}
        (self.data / f"payout-epoch-{epoch}.json").write_text(json.dumps(dist, indent=2))
        log(f"epoch {epoch} settled: reward {Web3.from_wei(reward, 'ether')}, fee {Web3.from_wei(fee, 'ether')}, "
            f"{len(dist['payouts'])} payees, round {round_id}")
        return dist

    async def settle_loop(self, payout_contract) -> None:
        settled = set()
        while True:
            try:
                now = await asyncio.to_thread(self.chain.now)
                for epoch in sorted(self.books):
                    if epoch in settled:
                        continue
                    if now >= self.chain.genesis + (epoch + 1) * self.chain.epoch_length + self.chain.grace:
                        await asyncio.to_thread(self.settle, epoch, payout_contract)
                        settled.add(epoch)
            except Exception as exc:
                log(f"settlement failed: {exc}")
            await asyncio.sleep(10)

    # -- connections -----------------------------------------------------------------------------------
    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        w = None
        try:
            while line := await reader.readline():
                try:
                    msg = json.loads(line)
                    mid, method, p = msg.get("id"), msg.get("method"), msg.get("params", {})
                except ValueError:
                    break
                if method == "subscribe":
                    payout = Web3.to_checksum_address(p["payout"])
                    w = Worker(self.next_wid, payout, str(p.get("worker", "worker"))[:32], writer, self.start_difficulty)
                    self.next_wid += 1
                    self.workers[w.wid] = w
                    writer.write((json.dumps({"id": mid, "result": {"worker_id": w.wid, "nonce_prefix": w.wid}}) + "\n").encode())
                    log(f"worker {w.wid} '{w.name}' subscribed, payout {payout}")
                    await self.send_job(w)
                elif method == "share" and w:
                    err = await asyncio.to_thread(self.check_share, w, int(p["epoch"]), int(p["nonce"]))
                    if err:
                        self.stats["rejected"] += 1
                        writer.write((json.dumps({"id": mid, "error": err}) + "\n").encode())
                    else:
                        self.stats["shares"] += 1
                        w.shares += 1
                        w.shares_since += 1
                        writer.write((json.dumps({"id": mid, "result": {"accepted": True}}) + "\n").encode())
                        old = w.difficulty
                        self.retarget(w)
                        if w.difficulty != old:
                            await self.send_job(w)
                await writer.drain()
        finally:
            if w:
                self.workers.pop(w.wid, None)
            writer.close()


async def amain(args) -> None:
    key = load_key(args.key_env) or sys.exit(f"set {args.key_env} (pool operator key: pays gas, publishes roots)")
    chain = Chain(args.rpc, args.contract, key)
    del key
    payout_abi = json.loads((ROOT / "miner/proofminer/abi/PoolPayout.json").read_text())
    payout_contract = chain.w3.eth.contract(Web3.to_checksum_address(args.payout), abi=payout_abi)
    pool = Pool(chain, args.payout, args.fee_bps, chain.account.address, Path(args.data), args.start_difficulty, args.chain_spe)
    server = await asyncio.start_server(pool.handle, args.host, args.port)
    log(f"pool listening on {args.host}:{args.port} | payout contract {args.payout} | fee {args.fee_bps / 100}% | operator {chain.account.address}")
    await asyncio.gather(server.serve_forever(), pool.refresh_job(), pool.settle_loop(payout_contract))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rpc", required=True)
    ap.add_argument("--contract", required=True)
    ap.add_argument("--payout", required=True, help="PoolPayout contract (the pool's beneficiary)")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=3333)
    ap.add_argument("--fee-bps", type=int, default=100)
    ap.add_argument("--start-difficulty", type=int, default=1 << 26)
    ap.add_argument("--chain-spe", type=float, default=8.0, help="on-chain proofs per epoch the pool aims for")
    ap.add_argument("--data", default=str(ROOT / "pool-data"))
    ap.add_argument("--key-env", default="PROOFMINT_POOL_KEY")
    asyncio.run(amain(ap.parse_args()))


if __name__ == "__main__":
    main()
