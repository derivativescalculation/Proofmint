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
import json
import queue
import secrets
import sys
import threading
import time

from web3 import Web3

from reference.protocol import check, target

from . import preflight, selftest
from . import backends
from .keyenv import load_key
from .telemetry import Telemetry

MAX_DIFFICULTY = 1 << 128


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def require_memory(args, device, table_size: int) -> None:
    """Refuses to allocate a GPU table when memory is short. Never touches other processes."""
    res = preflight.check(table_size, device.name, args.device)
    for line in res.report().splitlines():
        log(line)
    if not res.ok:
        if getattr(args, "skip_preflight", False):
            log("  --skip-preflight given: continuing despite the problems above")
            return
        sys.exit(2)


def cmd_preflight(args) -> None:
    dev = pick_device(args)
    res = preflight.check(args.table_size, dev.name, args.device)
    print(res.report())
    sys.exit(0 if res.ok else 2)


def pick_device(args):
    try:
        return backends.resolve(args.backend, args.device, log=log)
    except RuntimeError as exc:
        sys.exit(str(exc))


def open_engine(args, dev, table_size: int):
    """Mining engines may fall back from CUDA to OpenCL only with --backend auto."""
    eng = backends.open_engine(dev, table_size, fallback=args.backend == "auto", log=log)
    log(f"engine: {type(eng).__name__} on {dev.name}")
    return eng


# -- commands --------------------------------------------------------------------------------------
def cmd_devices(_args) -> None:
    for b in ("opencl", "cuda"):
        for d in backends.list_devices(b):
            t = Telemetry(d.name).read()
            if b == "opencl":
                h = d.handle
                print(f"[opencl {d.index}] {d.name} | {h.platform.name} | {h.global_mem_size / 2**30:.1f} GiB | "
                      f"{h.max_compute_units} CUs | max alloc {h.max_mem_alloc_size / 2**20:.0f} MiB | {t.short()}")
            else:
                h = d.handle
                print(f"[cuda {d.index}] {d.name} | sm_{h.compute_capability[0]}{h.compute_capability[1]} | "
                      f"{h.total_mem / 2**30:.1f} GiB | {t.short()}")


def cmd_selftest(args) -> None:
    dev = pick_device(args)
    require_memory(args, dev, max(args.table_size, 70464240 if (args.ergo or args.vectors) else 0))
    engine = backends.open_engine(dev, args.table_size)  # self-test: no fallback
    log(f"{dev.name}: table build {engine.build_table(args.height):.2f}s")
    selftest.check_engine(engine, args.height, log=log)
    engine.destroy()
    if args.ergo:
        selftest.check_ergo_vector(dev, log=log)
    if args.vectors:
        log(f"  shared vectors: {selftest.check_shared_vectors(dev, log=log)} match")
    log("self-test passed")


def cmd_bench(args) -> None:
    dev = pick_device(args)
    tel = Telemetry(dev.name, args.device)
    require_memory(args, dev, args.table_size)
    engine = open_engine(args, dev, args.table_size)
    log(f"{dev.name}: table N={args.table_size:,} ({args.table_size * 32 / 2**30:.2f} GiB) built in {engine.build_table(1):.2f}s")
    selftest.check_engine(engine, 1, samples=16, log=log)
    engine.autotune()
    vram = tel.read()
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


class ProofLog:
    """Append-only JSON-lines record of every submission and claim (with transaction hashes)."""

    def __init__(self, path: str | None):
        self.path = path
        self.lock = threading.Lock()

    def write(self, **rec) -> None:
        if not self.path:
            return
        rec["time"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self.lock, open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")


def _tx(rcpt) -> str:
    return "0x" + bytes(rcpt["transactionHash"]).hex().removeprefix("0x")


class Submitter(threading.Thread):
    """Sends solutions sequentially so the GPU never waits on the chain."""

    # Don't spend gas on a proof the chain will reject because its submission window has closed.
    WINDOW_MARGIN_S = 6

    def __init__(self, chain, plog: ProofLog):
        super().__init__(daemon=True)
        self.chain, self.plog = chain, plog
        self.q: queue.Queue = queue.Queue()
        self.accepted = self.rejected = self.stale = 0
        self.gas: list[int] = []
        self.busy = False

    def run(self) -> None:
        while True:
            job, beneficiary, tip_bps, nonce, difficulty = self.q.get()
            self.busy = True
            try:
                if self.chain.now() >= job.epoch_end + self.chain.grace - self.WINDOW_MARGIN_S:
                    self.stale += 1
                    log(f"  stale     epoch {job.epoch} nonce {nonce:#018x}: submission window closing, not sent")
                    continue
                rcpt = self.chain.submit(job.epoch, beneficiary, tip_bps, nonce, difficulty)
                ok = rcpt["status"] == 1
                self.plog.write(kind="submit", epoch=job.epoch, beneficiary=beneficiary, tipBps=tip_bps,
                                nonce=str(nonce), difficulty=str(difficulty), tx=_tx(rcpt),
                                block=rcpt["blockNumber"], gasUsed=rcpt["gasUsed"], status=int(ok))
                if ok:
                    self.accepted += 1
                    self.gas.append(rcpt["gasUsed"])
                    log(f"  accepted  epoch {job.epoch} nonce {nonce:#018x} d={difficulty:,} -> {beneficiary[:10]}.. "
                        f"gas {rcpt['gasUsed']:,} tx {_tx(rcpt)}")
                else:
                    self.rejected += 1
                    log(f"  REJECTED  epoch {job.epoch} nonce {nonce:#018x} (reverted) tx {_tx(rcpt)}")
            except Exception as exc:  # network errors, window closed, duplicate...
                self.rejected += 1
                self.plog.write(kind="submit-error", epoch=job.epoch, nonce=str(nonce), error=str(exc)[:300])
                log(f"  REJECTED  epoch {job.epoch} nonce {nonce:#018x}: {exc}")
            finally:
                self.busy = False


class JobWatcher(threading.Thread):
    """Refreshes jobs and opens new epochs in the background so the GPU loop never waits on RPC.
    Over public mainnet endpoints a synchronous refresh took 22-31 s, which left the GPU idle."""

    INTERVAL_S = 5

    def __init__(self, chain, beneficiaries: list[str], tip_bps: int, plog: ProofLog):
        super().__init__(daemon=True)
        self.chain, self.beneficiaries, self.tip_bps, self.plog = chain, beneficiaries, tip_bps, plog
        self._lock = threading.Lock()
        self._jobs = None
        self._verified_epoch = None
        self._opened_for = -1

    def latest(self):
        with self._lock:
            return self._jobs

    def run(self) -> None:
        while True:
            t0 = time.time()
            try:
                cur = self.chain.current_epoch()
                jobs = self.chain.job_snapshot(self.beneficiaries, self.tip_bps, self._verified_epoch)
                have = next(iter(jobs.values())).epoch if jobs else -1
                if cur >= 0 and cur > have and self._opened_for != cur:
                    self._opened_for = cur
                    log(f"epoch {cur} has started; opening it on-chain")
                    rc = self.chain.open_epoch()
                    self.plog.write(kind="openEpoch", epoch=cur, tx=_tx(rc), block=rc["blockNumber"],
                                    gasUsed=rc["gasUsed"], status=rc["status"])
                if jobs:
                    self._verified_epoch = have
                    with self._lock:
                        self._jobs = jobs
            except Exception as exc:
                log(f"  job refresh failed ({str(exc)[:120]}); keeping the current job")
            time.sleep(max(0.0, self.INTERVAL_S - (time.time() - t0)))


def cmd_mine(args) -> None:
    from .chain import Chain

    key = load_key(args.key_env)
    if not key:
        sys.exit(f"set {args.key_env} (environment or .env) to a gas-only submitter key")
    chain = Chain(args.rpc, args.contract, key, args.block_tag)
    del key
    beneficiaries = [Web3.to_checksum_address(b) for b in args.beneficiary.split(",")]
    dev = pick_device(args)
    tel = Telemetry(dev.name, args.device)
    plog = ProofLog(args.proof_log)
    log(f"ProofMint miner | {dev.name} | chain {chain.chain_id} | contract {chain.address} | job tag '{chain.block_tag}'")
    log(f"beneficiaries {', '.join(beneficiaries)} | submitter {chain.account.address} | N={chain.table_size:,} | "
        f"epoch {chain.epoch_length}s + grace {chain.grace}s")

    while chain.current_epoch() < 0:
        wait = chain.genesis - chain.now()
        log(f"mining starts at {time.strftime('%H:%M:%S', time.localtime(chain.genesis))} (in {wait}s); waiting")
        time.sleep(min(max(wait, 1), 15))

    require_memory(args, dev, chain.table_size)
    engine = open_engine(args, dev, chain.table_size)
    sub = Submitter(chain, plog)
    sub.start()
    nonce = secrets.randbits(63)  # random start so several rigs on one beneficiary never overlap
    watcher = JobWatcher(chain, beneficiaries, args.tip_bps, plog)
    watcher.start()
    jobs: dict = {}
    epoch, hashrate, found = None, 0.0, 0
    last_status = last_rotate = 0.0
    who = 0
    t_start = time.time()

    while args.duration <= 0 or time.time() - t_start < args.duration:
        now = time.time()
        fresh = watcher.latest()  # never blocks on the network
        if fresh is None:
            if epoch is None:
                time.sleep(1)  # waiting for the first job to reach the job block
                continue
        else:
            new_epoch = next(iter(fresh.values())).epoch
            if new_epoch != epoch:
                jobs, epoch = fresh, new_epoch
                j = jobs[beneficiaries[0]]
                log(f"epoch {epoch}: challenge {j.challenge.hex()[:16]}... min difficulty {j.min_difficulty:,}")
                log(f"  building table: {engine.build_table(epoch, log=log):.2f}s")
                selftest.check_engine(engine, epoch, samples=8, log=lambda m: None)
                if not hashrate:
                    hashrate = engine.autotune()
            else:
                jobs = fresh

        if len(beneficiaries) > 1 and now - last_rotate > args.rotate_seconds:
            last_rotate, who = now, (who + 1) % len(beneficiaries)
        beneficiary = beneficiaries[who]
        job = jobs[beneficiary]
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
                sub.q.put((job, beneficiary, args.tip_bps, n, difficulty))
            else:
                log(f"  GPU result {n:#x} failed the CPU re-check; discarded")
        if args.duty < 1.0:
            time.sleep(r.seconds * (1 - args.duty) / args.duty)

        if now - last_status > args.status_every:
            last_status = now
            log(f"{hashrate / 1e6:6.2f} MH/s | epoch {job.epoch} d={difficulty:,} | found {found} accepted {sub.accepted} "
                f"rejected {sub.rejected} stale {sub.stale} | {reading.short()}")

    log("duration reached; waiting for queued submissions")
    while not sub.q.empty() or sub.busy:
        time.sleep(1)
    if sub.gas:
        log(f"session: found {found}, accepted {sub.accepted}, rejected {sub.rejected}, stale {sub.stale}; "
            f"submit gas min {min(sub.gas):,} / avg {sum(sub.gas) // len(sub.gas):,} / max {max(sub.gas):,}")
    engine.destroy()


def cmd_claim(args) -> None:
    from .chain import Chain

    key = load_key(args.key_env)
    chain = Chain(args.rpc, args.contract, key)
    del key
    plog = ProofLog(args.proof_log)
    for who in (Web3.to_checksum_address(b) for b in args.beneficiary.split(",")):
        epochs = chain.claimable_epochs(who)
        if not epochs:
            log(f"{who}: nothing to claim yet")
            continue
        before = chain.balance(who)
        rcpt = chain.claim_many(epochs, who)
        gained = chain.balance(who) - before
        plog.write(kind="claim", account=who, epochs=epochs, amount=str(gained), tx=_tx(rcpt),
                   block=rcpt["blockNumber"], gasUsed=rcpt["gasUsed"], status=rcpt["status"])
        sym = chain.token.functions.symbol().call()
        log(f"{who}: claimed epochs {epochs}: +{Web3.from_wei(gained, 'ether')} {sym} "
            f"(balance {Web3.from_wei(chain.balance(who), 'ether')}, gas {rcpt['gasUsed']:,}, tx {_tx(rcpt)})")


def main() -> None:
    p = argparse.ArgumentParser(prog="proofminer", description="ProofMint GPU miner (prototype)")
    p.add_argument("--device", type=int, default=0)
    p.add_argument("--backend", choices=backends.BACKENDS, default="opencl",
                   help="opencl (default, any vendor), cuda (NVIDIA), or auto (CUDA with OpenCL fallback)")
    p.add_argument("--skip-preflight", action="store_true", help="start even if the memory pre-flight fails")
    sp = p.add_subparsers(dest="cmd", required=True)

    pf = sp.add_parser("preflight", help="check host and GPU memory for a table of the given size")
    pf.add_argument("--table-size", type=int, default=1 << 26)
    pf.set_defaults(fn=cmd_preflight)

    sp.add_parser("devices").set_defaults(fn=cmd_devices)

    s = sp.add_parser("selftest")
    s.add_argument("--table-size", type=int, default=1 << 26)
    s.add_argument("--height", type=int, default=7)
    s.add_argument("--ergo", action="store_true", help="also check Ergo's official vector (2.1 GiB table)")
    s.add_argument("--vectors", action="store_true", help="also check every vector in vectors/autolykos2.json")
    s.set_defaults(fn=cmd_selftest)

    b = sp.add_parser("bench")
    b.add_argument("--table-size", type=int, default=1 << 26)
    b.add_argument("--seconds", type=float, default=20)
    b.set_defaults(fn=cmd_bench)

    for name, fn in (("mine", cmd_mine), ("claim", cmd_claim)):
        c = sp.add_parser(name)
        c.add_argument("--rpc", required=True)
        c.add_argument("--contract", required=True)
        c.add_argument("--beneficiary", required=True, help="address, or comma-separated addresses")
        c.add_argument("--proof-log", help="append JSON lines with every tx hash to this file")
        c.add_argument("--key-env", default="PROOFMINT_SUBMITTER_KEY")
        c.set_defaults(fn=fn)
        if name == "mine":
            c.add_argument("--tip-bps", type=int, default=0, help="share of credited work paid to the submitter")
            c.add_argument("--submissions-per-epoch", type=float, default=4.0)
            c.add_argument("--max-temp", type=int, default=83, help="pause mining at this GPU temperature (C)")
            c.add_argument("--duty", type=float, default=1.0, help="fraction of time the GPU mines (0-1]")
            c.add_argument("--block-tag", default="auto", help="'auto' = finalized on BSC (56/97), latest elsewhere")
            c.add_argument("--rotate-seconds", type=float, default=30, help="switch beneficiary this often (multi-address)")
            c.add_argument("--duration", type=float, default=0, help="stop after this many seconds (0 = run forever)")
            c.add_argument("--status-every", type=float, default=10)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
