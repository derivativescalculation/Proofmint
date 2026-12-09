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
        self.on_accept = None  # callback(epoch, beneficiary), set by the auto-claimer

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
                    if self.on_accept:
                        self.on_accept(job.epoch, beneficiary)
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


class AutoClaimer(threading.Thread):
    """Claims finished epochs for the beneficiaries, batched (one transaction per beneficiary every
    `every` seconds), paid by the submitter key. Rewards always go to the beneficiary; claiming only
    settles them. Knows the epochs this session earned in, plus a one-time scan of recent epochs."""

    def __init__(self, chain, beneficiaries: list[str], plog: ProofLog, every: float, lookback: int = 48):
        super().__init__(daemon=True)
        self.chain, self.beneficiaries, self.plog, self.every, self.lookback = chain, beneficiaries, plog, every, lookback
        self.pending: dict[str, set[int]] = {b: set() for b in beneficiaries}
        self.lock = threading.Lock()
        self.claimed_total = 0

    def note(self, epoch: int, beneficiary: str) -> None:
        with self.lock:
            self.pending.setdefault(beneficiary, set()).add(epoch)

    def _ready(self, epoch: int) -> bool:
        c = self.chain
        return c.now() >= c.genesis + (epoch + 1) * c.epoch_length + c.grace

    def run(self) -> None:
        try:  # earlier sessions may have left unclaimed epochs
            for b in self.beneficiaries:
                for e in self.chain.claimable_epochs(b, lookback=self.lookback):
                    self.note(e, b)
        except Exception as exc:
            log(f"auto-claim: initial scan failed ({exc}); continuing with this session's epochs")
        while True:
            time.sleep(min(self.every, 300))
            self.claim_due()

    def claim_due(self, force: bool = False) -> None:
        f = self.chain.mining.functions
        for b in self.beneficiaries:
            with self.lock:
                due = sorted(e for e in self.pending.get(b, ()) if self._ready(e))
            if not due:
                continue
            oldest_ready_for = self.chain.now() - (self.chain.genesis + (due[0] + 1) * self.chain.epoch_length + self.chain.grace)
            if not force and oldest_ready_for < self.every:
                continue  # batch: wait until the oldest finished epoch has waited `every` seconds
            ready = set(due)
            try:
                due = [e for e in due if not f.claimed(e, b).call()]  # someone may have claimed already
                if due:
                    before = self.chain.lots.functions.credited(b).call() if self.chain.lots else self.chain.balance(b)
                    rcpt = self.chain.claim_many(due, b)
                    after = self.chain.lots.functions.credited(b).call() if self.chain.lots else self.chain.balance(b)
                    gained = after - before
                    self.claimed_total += gained
                    self.plog.write(kind="claim", account=b, epochs=due, amount=str(gained), tx=_tx(rcpt),
                                    block=rcpt["blockNumber"], gasUsed=rcpt["gasUsed"], status=rcpt["status"])
                    where = "credited to your Portfolio (withdraw as PROOF or keep as lots)" if self.chain.lots else "sent to your wallet"
                    log(f"  claimed   {len(due)} epoch(s) for {b[:10]}..: +{Web3.from_wei(gained, 'ether')} PROOF, {where} "
                        f"(gas {rcpt['gasUsed']:,}, tx {_tx(rcpt)})")
                with self.lock:
                    self.pending[b] -= ready
            except Exception as exc:
                log(f"auto-claim for {b[:10]}.. failed, will retry: {exc}")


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


def resolve_devices(args) -> list:
    """--devices: "0", "0,1", "all", or explicit "cuda:0,opencl:0". Plain indices use --backend."""
    spec = args.devices if args.devices else str(args.device)
    if spec == "all":
        b = "cuda" if args.backend in ("cuda", "auto") and backends.list_devices("cuda") else "opencl"
        return backends.list_devices(b)
    out = []
    for part in spec.split(","):
        if ":" in part:
            b, i = part.split(":", 1)
            devs = backends.list_devices(b)
            if int(i) >= len(devs):
                sys.exit(f"device {part} not found")
            out.append(devs[int(i)])
        else:
            out.append(backends.resolve(args.backend, int(part), log=log))
    return out


class DeviceWorker(threading.Thread):
    """Mines on one device with its own engine/context and its own nonce range (worker id in bits 59-62)."""

    def __init__(self, wid: int, dev, args, chain, watcher, sub, beneficiaries, stop: threading.Event):
        super().__init__(daemon=True, name=f"gpu{wid}")
        self.wid, self.dev, self.args, self.chain, self.watcher, self.sub = wid, dev, args, chain, watcher, sub
        self.beneficiaries, self.stop = beneficiaries, stop
        self.tel = Telemetry(dev.name, dev.index)
        self.hashrate, self.found, self.hashes, self.overflow = 0.0, 0, 0, 0
        self.reading, self.error, self.engine_name, self.epoch, self.difficulty = None, None, "-", None, 0

    def tag(self) -> str:
        return f"[{self.wid}:{self.dev.backend}:{self.dev.index}]"

    def run(self) -> None:
        args, chain = self.args, self.chain
        engine = None
        try:
            engine = open_engine(args, self.dev, chain.table_size)
            self.engine_name = type(engine).__name__
            nonce = (self.wid << 59) | secrets.randbits(58)
            jobs, last_rotate, who, epoch_difficulty = {}, 0.0, 0, None
            while not self.stop.is_set():
                fresh = self.watcher.latest()
                if fresh is None:
                    if self.epoch is None:
                        time.sleep(1)
                        continue
                else:
                    new_epoch = next(iter(fresh.values())).epoch
                    if new_epoch != self.epoch:
                        jobs, self.epoch = fresh, new_epoch
                        secs = engine.build_table(self.epoch, log=log)
                        log(f"{self.tag()} epoch {self.epoch}: table built in {secs:.2f}s")
                        selftest.check_engine(engine, self.epoch, samples=8, log=lambda m: None)
                        if not self.hashrate:
                            self.hashrate = engine.autotune()
                        epoch_difficulty = None  # chosen once per epoch below, before any hashing
                    else:
                        jobs = fresh
                now = time.time()
                if len(self.beneficiaries) > 1 and now - last_rotate > args.rotate_seconds:
                    last_rotate, who = now, (who + 1) % len(self.beneficiaries)
                beneficiary = self.beneficiaries[who]
                job = jobs[beneficiary]
                if epoch_difficulty is None or epoch_difficulty < job.min_difficulty:
                    # The difficulty is part of the job header, so it is fixed before hashing and kept for the epoch.
                    epoch_difficulty = max(job.min_difficulty, int(self.hashrate * chain.epoch_length / args.submissions_per_epoch), 1)
                    epoch_difficulty = min(epoch_difficulty, MAX_DIFFICULTY)
                self.difficulty = difficulty = epoch_difficulty
                header = job.header(difficulty)

                self.reading = reading = self.tel.read()
                if args.max_temp and reading.temperature_c is not None and reading.temperature_c >= args.max_temp:
                    log(f"{self.tag()} GPU at {reading.temperature_c}C >= limit {args.max_temp}C; pausing")
                    while (rd := self.tel.read()).temperature_c is not None and rd.temperature_c > args.max_temp - 5:
                        time.sleep(2)

                r = engine.search(header, target(difficulty), nonce)
                nonce += r.hashes
                self.hashes += r.hashes
                self.hashrate = 0.8 * self.hashrate + 0.2 * (r.hashes / r.seconds) if self.hashrate else r.hashes / r.seconds
                if r.overflow:
                    self.overflow += r.overflow
                    log(f"{self.tag()} WARNING: {r.overflow} valid solutions exceeded the result buffer and were not "
                        f"submitted; difficulty {difficulty:,} is too low for batch {engine.batch:,}")
                for n in r.nonces:
                    ok, _ = check(header, n, job.epoch, chain.table_size, difficulty)  # independent CPU re-check
                    if ok:
                        self.found += 1
                        self.sub.q.put((job, beneficiary, args.tip_bps, n, difficulty))
                    else:
                        log(f"{self.tag()} GPU result {n:#x} failed the CPU re-check; discarded")
                if args.duty < 1.0:
                    time.sleep(r.seconds * (1 - args.duty) / args.duty)
        except Exception as exc:
            self.error = exc
            log(f"{self.tag()} worker stopped: {exc}")
        finally:
            if engine is not None:
                engine.destroy()


def cmd_mine(args) -> None:
    from .chain import Chain

    key = load_key(args.key_env)
    if not key:
        sys.exit(f"set {args.key_env} (environment or .env) to a gas-only submitter key")
    chain = Chain(args.rpc, args.contract, key, args.block_tag)
    del key
    beneficiaries = [Web3.to_checksum_address(b) for b in args.beneficiary.split(",")]
    devices = resolve_devices(args)
    plog = ProofLog(args.proof_log)
    names = ", ".join(f"{d.backend}:{d.index} {d.name}" for d in devices)
    log(f"ProofMint miner | {len(devices)} device(s): {names} | chain {chain.chain_id} | contract {chain.address} | "
        f"job tag '{chain.block_tag}'")
    log(f"beneficiaries {', '.join(beneficiaries)} | submitter {chain.account.address} | N={chain.table_size:,} | "
        f"epoch {chain.epoch_length}s + grace {chain.grace}s")

    while chain.current_epoch() < 0:
        wait = chain.genesis - chain.now()
        log(f"mining starts at {time.strftime('%H:%M:%S', time.localtime(chain.genesis))} (in {wait}s); waiting")
        time.sleep(min(max(wait, 1), 15))

    # Memory pre-flight for all tables together (several workers may share one physical GPU).
    require_memory(args, devices[0], chain.table_size * len(devices))
    sub = Submitter(chain, plog)
    if args.auto_claim:
        claimer = AutoClaimer(chain, beneficiaries, plog, args.claim_every * 3600)
        sub.on_accept = claimer.note
        claimer.start()
        log(f"auto-claim on: finished epochs are claimed every {args.claim_every:g} h (about $0.01 of gas per claim)")
    sub.start()
    watcher = JobWatcher(chain, beneficiaries, args.tip_bps, plog)
    watcher.start()
    stop = threading.Event()
    workers = [DeviceWorker(i, d, args, chain, watcher, sub, beneficiaries, stop) for i, d in enumerate(devices)]
    for w in workers:
        w.start()
        time.sleep(2)  # stagger context creation and table builds
    t_start = last_status = time.time()
    while args.duration <= 0 or time.time() - t_start < args.duration:
        time.sleep(1)
        if all(not w.is_alive() for w in workers):
            log("all device workers stopped")
            break
        if time.time() - last_status > args.status_every:
            last_status = time.time()
            total = sum(w.hashrate for w in workers if w.is_alive())
            per = " ".join(f"{w.tag()}{w.engine_name[:4]} {w.hashrate / 1e6:.2f}" for w in workers)
            rd = workers[0].reading.short() if workers[0].reading else ""
            log(f"{total / 1e6:6.2f} MH/s total ({per}) | found {sum(w.found for w in workers)} accepted {sub.accepted} "
                f"rejected {sub.rejected} stale {sub.stale} | {rd}")
    stop.set()
    for w in workers:
        w.join(timeout=60)
    log("duration reached; waiting for queued submissions")
    while not sub.q.empty() or sub.busy:
        time.sleep(1)
    for w in workers:
        log(f"{w.tag()} {w.engine_name}: {w.hashes:,} hashes, found {w.found}, overflow {w.overflow}, error {w.error!r}")
    if sub.gas:
        log(f"session: found {sum(w.found for w in workers)}, accepted {sub.accepted}, rejected {sub.rejected}, "
            f"stale {sub.stale}; submit gas min {min(sub.gas):,} / avg {sum(sub.gas) // len(sub.gas):,} / max {max(sub.gas):,}")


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
        before = chain.lots.functions.credited(who).call() if chain.lots else chain.balance(who)
        rcpt = chain.claim_many(epochs, who)
        gained = (chain.lots.functions.credited(who).call() if chain.lots else chain.balance(who)) - before
        plog.write(kind="claim", account=who, epochs=epochs, amount=str(gained), tx=_tx(rcpt),
                   block=rcpt["blockNumber"], gasUsed=rcpt["gasUsed"], status=rcpt["status"])
        sym = chain.token.functions.symbol().call()
        if chain.lots:
            sym += " entitlement credited to MiningLots (use `lots issue` or `lots withdraw`)"
        log(f"{who}: claimed epochs {epochs}: +{Web3.from_wei(gained, 'ether')} {sym} "
            f"(balance {Web3.from_wei(chain.balance(who), 'ether')}, gas {rcpt['gasUsed']:,}, tx {_tx(rcpt)})")


def cmd_lots(args) -> None:
    from .chain import Chain

    key = load_key(args.key_env) if args.action != "status" else None
    if args.action != "status" and not key:
        sys.exit(f"set {args.key_env} (environment or .env) to the beneficiary account's own key")
    chain = Chain(args.rpc, args.contract, key)
    del key
    if chain.lots is None:
        sys.exit("this deployment has mining lots disabled (lotSize 0): claims mint PROOF directly")
    sym = chain.token.functions.symbol().call()
    who = Web3.to_checksum_address(args.account) if args.account else chain.account.address
    if args.action == "status":
        st = chain.lots_status(who)
        L = st["lotSize"]
        log(f"{who}: lot size {Web3.from_wei(L, 'ether')} {sym} | entitlement not yet used {Web3.from_wei(st['progress'], 'ether')} "
            f"{sym} ({st['progress'] // L} whole lots issuable) | lots held {st['lotsHeld']} | credited total "
            f"{Web3.from_wei(st['credited'], 'ether')} | {sym} balance {Web3.from_wei(st['proofBalance'], 'ether')}")
        return
    if args.action == "issue":
        rc = chain.issue_lots(args.max)
    elif args.action == "withdraw":
        amount = chain.lots.functions.progress(who).call() if args.amount == "all" else Web3.to_wei(args.amount, "ether")
        rc = chain.withdraw_entitlement(amount, Web3.to_checksum_address(args.to) if args.to else who)
    else:
        rc = chain.redeem_lots([int(x) for x in args.ids])
    log(f"lots {args.action}: status {rc['status']}, gas {rc['gasUsed']:,}, tx {_tx(rc)}")
    st = chain.lots_status(who)
    log(f"now: entitlement {Web3.from_wei(st['progress'], 'ether')} {sym}, lots held {st['lotsHeld']}, "
        f"{sym} balance {Web3.from_wei(st['proofBalance'], 'ether')}")


def cmd_pool(args) -> None:
    from .pool_client import PoolConnection, mine_pool

    dev = pick_device(args)
    conn = PoolConnection(args.url, args.payout, args.worker, log=log)
    log(f"connected to pool {args.url} as worker {conn.worker_id} ({args.worker}), payout {args.payout}")
    require_memory(args, dev, conn.job["table_size"])
    engine = open_engine(args, dev, conn.job["table_size"])
    try:
        mine_pool(engine, conn, args.duration, log=log, status_every=args.status_every)
    finally:
        engine.destroy()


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

    pp = sp.add_parser("pool", help="mine for a ProofMint pool")
    pp.add_argument("--url", required=True, help="host:port")
    pp.add_argument("--payout", required=True, help="your payout address")
    pp.add_argument("--worker", default="rig")
    pp.add_argument("--duration", type=float, default=0)
    pp.add_argument("--status-every", type=float, default=30)
    pp.set_defaults(fn=cmd_pool)

    lp = sp.add_parser("lots", help="mining lots: status | issue | withdraw | redeem (owner actions)")
    lp.add_argument("action", choices=["status", "issue", "withdraw", "redeem"])
    lp.add_argument("ids", nargs="*", help="lot ids (redeem)")
    lp.add_argument("--rpc", required=True)
    lp.add_argument("--contract", required=True)
    lp.add_argument("--account", help="account to show (status); defaults to the key's address")
    lp.add_argument("--key-env", default="PROOFMINT_ACCOUNT_KEY", help="env var with the beneficiary's own key")
    lp.add_argument("--max", type=int, default=50, help="issue: at most this many lots")
    lp.add_argument("--amount", default="all", help="withdraw: PROOF amount or 'all'")
    lp.add_argument("--to", help="withdraw: recipient (defaults to the account)")
    lp.set_defaults(fn=cmd_lots)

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
            c.add_argument("--submissions-per-epoch", type=float, default=2.0,
                           help="proofs to aim for per epoch; fewer means less gas for the same expected reward")
            c.add_argument("--max-temp", type=int, default=83, help="pause mining at this GPU temperature (C)")
            c.add_argument("--duty", type=float, default=1.0, help="fraction of time the GPU mines (0-1]")
            c.add_argument("--block-tag", default="auto", help="'auto' = finalized on BSC (56/97), latest elsewhere")
            c.add_argument("--rotate-seconds", type=float, default=30, help="switch beneficiary this often (multi-address)")
            c.add_argument("--duration", type=float, default=0, help="stop after this many seconds (0 = run forever)")
            c.add_argument("--devices", help="devices to mine on: 0 | 0,1 | all | cuda:0,opencl:0 (default: --device)")
            c.add_argument("--status-every", type=float, default=10)
            c.add_argument("--auto-claim", action="store_true", help="claim finished epochs automatically (submitter pays gas)")
            c.add_argument("--claim-every", type=float, default=6, help="auto-claim batching interval in hours")

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
