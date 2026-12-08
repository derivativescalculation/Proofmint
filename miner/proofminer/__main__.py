"""ProofMint Miner (prototype) command line.

    python -m proofminer devices
    python -m proofminer selftest [--ergo]
    python -m proofminer bench [--seconds 20]
    python -m proofminer mine  --rpc URL --contract ADDR --beneficiary ADDR
    python -m proofminer claim --rpc URL --contract ADDR --beneficiary ADDR

Transactions are signed with the key in $PROOFMINT_SUBMITTER_KEY. It only pays gas and never
receives rewards, so use a throwaway key with a little BNB. Never put a seed phrase or the
beneficiary wallet's key here.
"""
from __future__ import annotations

import argparse
import os
import queue
import secrets
import sys
import threading
import time

from web3 import Web3

from reference.protocol import check, target

from . import selftest
from .engine import GpuEngine, list_devices
from .telemetry import Telemetry

MAX_DIFFICULTY = 1 << 128


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def pick_device(index: int):
    devices = list_devices()
    if not devices:
        sys.exit("no OpenCL GPU found")
    if index >= len(devices):
        sys.exit(f"device {index} not found ({len(devices)} available)")
    return devices[index]


# -- commands --------------------------------------------------------------------------------------
def cmd_devices(_args) -> None:
    for i, d in enumerate(list_devices()):
        t = Telemetry(d.name).read()
        print(f"[{i}] {d.name} | {d.platform.name} | {d.global_mem_size / 2**30:.1f} GiB | "
              f"{d.max_compute_units} CUs | max alloc {d.max_mem_alloc_size / 2**20:.0f} MiB | {t.short()}")


def cmd_selftest(args) -> None:
    dev = pick_device(args.device)
    engine = GpuEngine(dev, args.table_size)
    log(f"{dev.name}: table build {engine.build_table(args.height):.2f}s")
    selftest.check_engine(engine, args.height, log=log)
    if args.ergo:
        del engine
        selftest.check_ergo_vector(dev, log=log)
    log("self-test passed")


def cmd_bench(args) -> None:
    dev = pick_device(args.device)
    tel = Telemetry(dev.name, args.device)
    engine = GpuEngine(dev, args.table_size)
    log(f"{dev.name}: table N={args.table_size:,} ({args.table_size * 32 / 2**30:.2f} GiB) built in {engine.build_table(1):.2f}s")
    selftest.check_engine(engine, 1, samples=16, log=log)
    engine.autotune()
    header, nonce, hashes, t0 = secrets.token_bytes(32), 0, 0, time.perf_counter()
    samples = []
    while time.perf_counter() - t0 < args.seconds:
        r = engine.search(header, 0, nonce)
        nonce += r.hashes
        hashes += r.hashes
        samples.append(tel.read())
    secs = time.perf_counter() - t0
    rate = hashes / secs
    power = [s.power_w for s in samples if s.power_w]
    temps = [s.temperature_c for s in samples if s.temperature_c is not None]
    log(f"hashrate {rate / 1e6:.2f} MH/s over {secs:.1f}s (batch {engine.batch:,})")
    if power:
        avg = sum(power) / len(power)
        log(f"avg power {avg:.0f} W -> {rate / avg / 1e3:.1f} kH/J; max temp {max(temps)}C")


class Submitter(threading.Thread):
    """Sends solutions sequentially so the GPU never waits on the chain."""

    def __init__(self, chain, beneficiary: str, tip_bps: int):
        super().__init__(daemon=True)
        self.chain, self.beneficiary, self.tip_bps = chain, beneficiary, tip_bps
        self.q: queue.Queue = queue.Queue()
        self.accepted = self.rejected = 0
        self.work = 0

    def run(self) -> None:
        while True:
            epoch, nonce, difficulty = self.q.get()
            try:
                rcpt = self.chain.submit(epoch, self.beneficiary, self.tip_bps, nonce, difficulty)
                if rcpt["status"] == 1:
                    self.accepted += 1
                    self.work += difficulty
                    log(f"  accepted  epoch {epoch} nonce {nonce:#018x} d={difficulty:,} gas {rcpt['gasUsed']:,}")
                else:
                    self.rejected += 1
                    log(f"  REJECTED  epoch {epoch} nonce {nonce:#018x} (reverted)")
            except Exception as exc:  # network errors, window closed, duplicate...
                self.rejected += 1
                log(f"  REJECTED  epoch {epoch} nonce {nonce:#018x}: {exc}")


def cmd_mine(args) -> None:
    from .chain import Chain

    key = os.environ.get(args.key_env)
    if not key:
        sys.exit(f"set ${args.key_env} to a gas-only submitter key")
    chain = Chain(args.rpc, args.contract, key, args.block_tag)
    beneficiary = Web3.to_checksum_address(args.beneficiary)
    dev = pick_device(args.device)
    tel = Telemetry(dev.name, args.device)
    log(f"ProofMint miner | {dev.name} | chain {chain.chain_id} | contract {chain.address}")
    log(f"beneficiary {beneficiary} | submitter {chain.account.address} | N={chain.table_size:,} | "
        f"epoch {chain.epoch_length}s + grace {chain.grace}s")

    engine = GpuEngine(dev, chain.table_size)
    sub = Submitter(chain, beneficiary, args.tip_bps)
    sub.start()
    nonce = secrets.randbits(63)  # random start so several rigs on one beneficiary never overlap
    job, hashrate, last_status, last_job_check, opened_for = None, 0.0, 0.0, 0.0, -1
    found = 0

    while True:
        now = time.time()
        if job is None or now - last_job_check > 3:
            last_job_check = now
            cur, last = chain.current_epoch(), chain.last_opened()
            if cur > last and opened_for != cur:
                opened_for = cur
                log(f"epoch {cur} has started; opening it on-chain")
                chain.open_epoch()
            new = chain.job(beneficiary, args.tip_bps)
            if job is None or new.epoch != job.epoch:
                job = new
                if engine.table_height != job.epoch:
                    log(f"epoch {job.epoch}: challenge {job.challenge.hex()[:16]}... min difficulty {job.min_difficulty:,}")
                    log(f"  building table: {engine.build_table(job.epoch):.2f}s")
                    selftest.check_engine(engine, job.epoch, samples=8, log=lambda m: None)
                    if not hashrate:
                        hashrate = engine.autotune()
            job.min_difficulty = new.min_difficulty

        difficulty = max(job.min_difficulty, int(hashrate * chain.epoch_length / args.submissions_per_epoch), 1)
        difficulty = min(difficulty, MAX_DIFFICULTY)

        reading = tel.read()
        if args.max_temp and reading.temperature_c is not None and reading.temperature_c >= args.max_temp:
            log(f"GPU at {reading.temperature_c}C >= limit {args.max_temp}C; pausing")
            while (r := tel.read()).temperature_c is not None and r.temperature_c > args.max_temp - 5:
                time.sleep(2)

        r = engine.search(job.header, target(difficulty), nonce)
        nonce += r.hashes
        hashrate = 0.8 * hashrate + 0.2 * (r.hashes / r.seconds) if hashrate else r.hashes / r.seconds
        for n in r.nonces:
            ok, _ = check(job.header, n, job.epoch, chain.table_size, difficulty)  # independent CPU re-check
            if ok:
                found += 1
                sub.q.put((job.epoch, n, difficulty))
            else:
                log(f"  GPU result {n:#x} failed the CPU re-check; discarded")
        if args.duty < 1.0:
            time.sleep(r.seconds * (1 - args.duty) / args.duty)

        if now - last_status > args.status_every:
            last_status = now
            pending = chain.pending_reward(job.epoch, beneficiary)
            log(f"{hashrate / 1e6:6.2f} MH/s | epoch {job.epoch} d={difficulty:,} | found {found} "
                f"accepted {sub.accepted} rejected {sub.rejected} | epoch share now "
                f"{Web3.from_wei(pending, 'ether'):.4f} PROOF | {reading.short()}")


def cmd_claim(args) -> None:
    from .chain import Chain

    key = os.environ.get(args.key_env)
    chain = Chain(args.rpc, args.contract, key)
    who = Web3.to_checksum_address(args.beneficiary)
    epochs = chain.claimable_epochs(who)
    if not epochs:
        log("nothing to claim yet")
        return
    before = chain.balance(who)
    rcpt = chain.claim_many(epochs, who)
    log(f"claimed epochs {epochs}: +{Web3.from_wei(chain.balance(who) - before, 'ether')} PROOF "
        f"(gas {rcpt['gasUsed']:,}, status {rcpt['status']})")


def main() -> None:
    p = argparse.ArgumentParser(prog="proofminer", description="ProofMint GPU miner (prototype)")
    p.add_argument("--device", type=int, default=0)
    sp = p.add_subparsers(dest="cmd", required=True)

    sp.add_parser("devices").set_defaults(fn=cmd_devices)

    s = sp.add_parser("selftest")
    s.add_argument("--table-size", type=int, default=1 << 26)
    s.add_argument("--height", type=int, default=7)
    s.add_argument("--ergo", action="store_true", help="also check Ergo's official vector (2.1 GiB table)")
    s.set_defaults(fn=cmd_selftest)

    b = sp.add_parser("bench")
    b.add_argument("--table-size", type=int, default=1 << 26)
    b.add_argument("--seconds", type=float, default=20)
    b.set_defaults(fn=cmd_bench)

    for name, fn in (("mine", cmd_mine), ("claim", cmd_claim)):
        c = sp.add_parser(name)
        c.add_argument("--rpc", required=True)
        c.add_argument("--contract", required=True)
        c.add_argument("--beneficiary", required=True)
        c.add_argument("--key-env", default="PROOFMINT_SUBMITTER_KEY")
        c.set_defaults(fn=fn)
        if name == "mine":
            c.add_argument("--tip-bps", type=int, default=0, help="share of credited work paid to the submitter")
            c.add_argument("--submissions-per-epoch", type=float, default=4.0)
            c.add_argument("--max-temp", type=int, default=83, help="pause mining at this GPU temperature (C)")
            c.add_argument("--duty", type=float, default=1.0, help="fraction of time the GPU mines (0-1]")
            c.add_argument("--block-tag", default="latest", help="use 'finalized' on BSC to ignore reorgable jobs")
            c.add_argument("--status-every", type=float, default=10)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
