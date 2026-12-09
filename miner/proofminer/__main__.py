"""ProofMint Miner (prototype) command line.

    python -m proofminer devices
    python -m proofminer selftest [--ergo]
    python -m proofminer bench [--seconds 20]
    python -m proofminer mine  --rpc URL --contract ADDR --beneficiary ADDR
    python -m proofminer claim --rpc URL --contract ADDR --beneficiary ADDR

Transactions are signed with the key in $PROOFMINT_SUBMITTER_KEY. It only pays gas and never
receives rewards, so use a throwaway key with a little BNB. Never put a seed phrase or the
beneficiary wallet's key here. Use one gas key per PC: two miners sharing a key collide on nonces.
"""
from __future__ import annotations

import argparse
import json
import queue
import secrets
import sys
import threading
import time
from collections import Counter

from web3 import Web3

from reference.protocol import check, target

from . import preflight, selftest
from . import backends
from .keyenv import load_key
from .safety import scrub
from .telemetry import Telemetry

MAX_DIFFICULTY = 1 << 128


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), scrub(msg), flush=True)  # never prints a full RPC URL


def prog_name() -> str:
    """Command name to show in messages: the packaged program, or the module when run from source."""
    if getattr(sys, "frozen", False):
        return "ProofMint-Miner.exe" if sys.platform == "win32" else "ProofMint-Miner"
    return "python -m proofminer"


def table_desc(table_size: int) -> str:
    return f"N={table_size:,} (table {table_size * preflight.ELEMENT_BYTES / 2**30:.2f} GiB on the GPU, 32 bytes per element)"


def require_memory(args, device, table_size: int, ordinal: int | None = None, gpu_tables: int = 1,
                   host_tables: int = 1) -> None:
    """Refuses to allocate a GPU table when memory is short. Never touches other processes."""
    res = preflight.check(table_size, device.name, args.device if ordinal is None else ordinal, gpu_tables, host_tables)
    log(f"{device.backend}:{device.index} {device.name}")
    for line in res.report().splitlines():
        log(line)
    if not res.ok:
        if getattr(args, "skip_preflight", False):
            log("  --skip-preflight given: continuing despite the problems above")
            return
        sys.exit(2)


def memory_plan(devices: list, listings: dict[str, list]) -> list[tuple[object, int, int]]:
    """One pre-flight per physical GPU: (device, NVML ordinal among GPUs with the same name, tables on it).
    `listings` maps each backend to its full device list (to find the ordinal). The same GPU selected twice,
    e.g. cuda:0 and opencl:0, is checked once with both tables."""
    keys = []
    for d in devices:
        same = [x for x in listings.get(d.backend, []) if x.name == d.name and x.index < d.index]
        keys.append((d.name, len(same)))
    counts = Counter(keys)
    plan, done = [], set()
    for d, key in zip(devices, keys):
        if key not in done:
            done.add(key)
            plan.append((d, key[1], counts[key]))
    return plan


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
                kind = " | integrated" if d.integrated else ""
                print(f"[opencl {d.index}] {d.name} | {h.platform.name} | {h.global_mem_size / 2**30:.1f} GiB | "
                      f"{h.max_compute_units} CUs | max alloc {h.max_mem_alloc_size / 2**20:.0f} MiB{kind} | {t.short()}")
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
    log(f"{dev.name}: table {table_desc(args.table_size)} built in {engine.build_table(1):.2f}s")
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
    """Append-only JSON-lines record of every submission, claim and worker error (with transaction hashes)."""

    def __init__(self, path: str | None):
        self.path = path
        self.lock = threading.Lock()

    def write(self, **rec) -> None:
        if not self.path:
            return
        rec = {k: scrub(v) if isinstance(v, str) else v for k, v in rec.items()}
        rec["time"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self.lock, open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")


def _tx(rcpt) -> str:
    return "0x" + bytes(rcpt["transactionHash"]).hex().removeprefix("0x")


class Submitter(threading.Thread):
    """Sends solutions sequentially so the GPU never waits on the chain. Transient send errors are retried by
    the chain client until the proof's submission window closes."""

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
        self._clock_offset = None  # block time minus local time, for when the RPC is briefly unreachable

    def _block_time(self) -> float:
        try:
            now = self.chain.now()
            self._clock_offset = now - time.time()
            return now
        except Exception:
            # Before any successful read, assume the local clock (BSC block times track wall time closely).
            return time.time() + (self._clock_offset or 0)

    def run(self) -> None:
        while True:
            item = self.q.get()
            self.busy = True
            try:
                self.handle(*item)
            finally:
                self.busy = False

    def handle(self, job, beneficiary, tip_bps, nonce, difficulty) -> None:
        try:
            now = self._block_time()
            closes = job.epoch_end + self.chain.grace - self.WINDOW_MARGIN_S
            if now >= closes:
                self.stale += 1
                log(f"  stale     epoch {job.epoch} nonce {nonce:#018x}: submission window closing, not sent")
                return
            deadline = time.time() + (closes - now)  # local clock: retries stop when the window closes
            rcpt = self.chain.submit(job.epoch, beneficiary, tip_bps, nonce, difficulty, deadline=deadline)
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
        except Exception as exc:  # network down for the whole window, duplicate, out of gas...
            self.rejected += 1
            self.plog.write(kind="submit-error", epoch=job.epoch, nonce=str(nonce), error=str(exc)[:300])
            log(f"  REJECTED  epoch {job.epoch} nonce {nonce:#018x}: {str(exc)[:300]}")


class GasWatch(threading.Thread):
    """Watches the gas wallet. Below the cost of one submit, mining pauses (the `gate` is cleared) with a clear
    message, and resumes when the wallet is funded. Also checks for a gas key shared with another miner."""

    EVERY_S = 60.0
    EMPTY_EVERY_S = 15.0

    def __init__(self, chain, plog: ProofLog, gate: threading.Event):
        super().__init__(daemon=True)
        self.chain, self.plog, self.gate = chain, plog, gate
        self.address = chain.account.address
        gate.set()

    def check_once(self) -> None:
        try:
            bal, cost = self.chain.gas_balance(), self.chain.submit_cost()
        except Exception as exc:
            log(f"  gas balance check failed ({str(exc)[:120]}); will retry")
            return
        if bal < cost:
            if self.gate.is_set():
                self.gate.clear()
                log(f"gas wallet empty, send BNB to {self.address} (BNB Chain). It has {Web3.from_wei(bal, 'ether')} BNB "
                    f"and one proof needs {Web3.from_wei(cost, 'ether')} BNB. Mining is paused and resumes by itself "
                    f"when the BNB arrives.")
                self.plog.write(kind="gas-empty", address=self.address, balance=str(bal), needed=str(cost))
        elif not self.gate.is_set():
            self.gate.set()
            log(f"gas wallet funded ({Web3.from_wei(bal, 'ether')} BNB); mining resumes")
            self.plog.write(kind="gas-funded", address=self.address, balance=str(bal))
        try:
            self.chain.check_shared_key()
        except Exception:
            pass

    def run(self) -> None:
        while True:
            self.check_once()
            time.sleep(self.EVERY_S if self.gate.is_set() else self.EMPTY_EVERY_S)


class AutoClaimer(threading.Thread):
    """Claims finished epochs for the beneficiaries, batched (one transaction per beneficiary every
    `every` seconds), paid by the submitter key. Rewards always go to the beneficiary; claiming only
    settles them. Knows the epochs this session earned in, plus a one-time scan of recent epochs.
    An epoch leaves the pending set only once `claimed(epoch, beneficiary)` is true on-chain."""

    MAX_FAILURES = 6  # an epoch that cannot be claimed this many times in a row is dropped (with a message)

    def __init__(self, chain, beneficiaries: list[str], plog: ProofLog, every: float, lookback: int = 48):
        super().__init__(daemon=True)
        self.chain, self.beneficiaries, self.plog, self.every, self.lookback = chain, beneficiaries, plog, every, lookback
        self.pending: dict[str, set[int]] = {b: set() for b in beneficiaries}
        self.failures: Counter = Counter()
        self.lock = threading.Lock()
        self.claimed_total = 0

    def note(self, epoch: int, beneficiary: str) -> None:
        with self.lock:
            self.pending.setdefault(beneficiary, set()).add(epoch)

    def _forget(self, beneficiary: str, epochs) -> None:
        with self.lock:
            self.pending[beneficiary] -= set(epochs)
        for e in epochs:
            self.failures.pop((beneficiary, e), None)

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
            try:
                self.claim_due()
            except Exception as exc:  # one RPC hiccup must not end automatic claims for the session
                log(f"auto-claim: check failed ({scrub(str(exc))[:160]}); retrying later")

    def _credited(self, b: str) -> int:
        return self.chain.lots.functions.credited(b).call() if self.chain.lots else self.chain.balance(b)

    def claim_due(self, force: bool = False) -> None:
        from .chain import ClaimWouldRevert, NothingToClaim

        f = self.chain.mining.functions
        for b in self.beneficiaries:
            with self.lock:
                due = sorted(e for e in self.pending.get(b, ()) if self._ready(e))
            if not due:
                continue
            oldest_ready_for = self.chain.now() - (self.chain.genesis + (due[0] + 1) * self.chain.epoch_length + self.chain.grace)
            if not force and oldest_ready_for < self.every:
                continue  # batch: wait until the oldest finished epoch has waited `every` seconds
            try:
                todo = [e for e in due if not f.claimed(e, b).call()]
                self._forget(b, set(due) - set(todo))  # claimed already (by us earlier, or by anyone)
                if not todo:
                    continue
                before = self._credited(b)
                try:
                    rcpt = self.chain.claim_many(todo, b)
                except NothingToClaim:
                    rcpt = None
                except ClaimWouldRevert as exc:
                    rcpt = None
                    for e in todo:
                        self.failures[(b, e)] += 1
                    log(f"auto-claim for {b[:10]}..: {exc}")
                done = [e for e in todo if f.claimed(e, b).call()]
                self._forget(b, done)
                if rcpt is not None:
                    ok = rcpt["status"] == 1
                    gained = self._credited(b) - before if ok else 0
                    self.plog.write(kind="claim", account=b, epochs=done if ok else todo, amount=str(gained), tx=_tx(rcpt),
                                    block=rcpt["blockNumber"], gasUsed=rcpt["gasUsed"], status=rcpt["status"])
                    if ok:
                        self.claimed_total += gained
                        where = "credited to your Portfolio (withdraw as PROOF or keep as lots)" if self.chain.lots else "sent to your wallet"
                        log(f"  claimed   {len(done)} epoch(s) for {b[:10]}..: +{Web3.from_wei(gained, 'ether')} PROOF, {where} "
                            f"(gas {rcpt['gasUsed']:,}, tx {_tx(rcpt)})")
                    else:
                        for e in todo:
                            if e not in done:
                                self.failures[(b, e)] += 1
                        log(f"  claim transaction for {b[:10]}.. reverted (tx {_tx(rcpt)}); will retry")
                for e in todo:
                    if e not in done and self.failures[(b, e)] >= self.MAX_FAILURES:
                        self._forget(b, [e])
                        log(f"auto-claim: epoch {e} for {b[:10]}.. could not be claimed after {self.MAX_FAILURES} tries; "
                            f"giving up on it (claim it from the Portfolio page or with `{prog_name()} claim`)")
            except Exception as exc:
                log(f"auto-claim for {b[:10]}.. failed, will retry: {str(exc)[:200]}")


class JobWatcher(threading.Thread):
    """Refreshes jobs and opens new epochs in the background so the GPU loop never waits on RPC.
    Over public mainnet endpoints a synchronous refresh took 22-31 s, which left the GPU idle."""

    INTERVAL_S = 5
    OPEN_BACKOFF_S = 5.0
    OPEN_BACKOFF_MAX_S = 120.0

    def __init__(self, chain, beneficiaries: list[str], tip_bps: int, plog: ProofLog):
        super().__init__(daemon=True)
        self.chain, self.beneficiaries, self.tip_bps, self.plog = chain, beneficiaries, tip_bps, plog
        self._lock = threading.Lock()
        self._jobs = None
        self._verified_epoch = None
        self._opened_for = -1
        self._open_failures = 0
        self._next_open = 0.0

    def latest(self):
        with self._lock:
            return self._jobs

    def try_open(self, cur: int) -> None:
        """Opens epoch `cur` on-chain. It counts as done only after a successful receipt (or once the epoch is
        open at the latest block, e.g. opened by another miner); failures are retried with backoff."""
        try:
            if self.chain.epoch_opened(cur):
                self._opened_for, self._open_failures = cur, 0
                return
            log(f"epoch {cur} has started; opening it on-chain")
            rc = self.chain.open_epoch()
            self.plog.write(kind="openEpoch", epoch=cur, tx=_tx(rc), block=rc["blockNumber"],
                            gasUsed=rc["gasUsed"], status=rc["status"])
            if rc["status"] == 1 or self.chain.epoch_opened(cur):
                self._opened_for, self._open_failures = cur, 0
                return
            raise RuntimeError(f"openEpoch reverted (tx {_tx(rc)})")
        except Exception as exc:
            self._open_failures += 1
            wait = min(self.OPEN_BACKOFF_S * 2 ** (self._open_failures - 1), self.OPEN_BACKOFF_MAX_S)
            self._next_open = time.time() + wait
            self.plog.write(kind="openEpoch-error", epoch=cur, error=str(exc)[:300])
            log(f"  opening epoch {cur} failed ({str(exc)[:120]}); retrying in {wait:.0f}s")

    def refresh(self) -> None:
        cur = self.chain.current_epoch()
        jobs = self.chain.job_snapshot(self.beneficiaries, self.tip_bps, self._verified_epoch)
        have = next(iter(jobs.values())).epoch if jobs else -1
        if cur >= 0 and cur > have and self._opened_for != cur and time.time() >= self._next_open:
            self.try_open(cur)
        if jobs:
            self._verified_epoch = have
            with self._lock:
                self._jobs = jobs

    def run(self) -> None:
        while True:
            t0 = time.time()
            try:
                self.refresh()
            except Exception as exc:
                log(f"  job refresh failed ({str(exc)[:120]}); keeping the current job")
            time.sleep(max(0.0, self.INTERVAL_S - (time.time() - t0)))


def resolve_devices(args) -> list:
    """--devices: "0", "0,1", "all", or explicit "cuda:0,opencl:0". Plain indices use --backend.
    "all" skips integrated GPUs when a discrete GPU exists (select them explicitly to use them)."""
    spec = args.devices if args.devices else str(args.device)
    if spec == "all":
        b = "cuda" if args.backend in ("cuda", "auto") and backends.list_devices("cuda") else "opencl"
        devs = backends.list_devices(b)
        if not devs:
            sys.exit(f"no {b} GPU found; check the GPU driver, then run `{prog_name()} devices`")
        chosen, skipped = backends.prefer_discrete(devs)
        for d in skipped:
            log(f"skipping integrated GPU {d.backend}:{d.index} {d.name}: a discrete GPU is present "
                f"(use --devices {d.backend}:{d.index} to mine on it anyway)")
        return chosen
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
    """Mines on one device with its own engine/context and its own nonce range (worker id in bits 59-62).

    A failing engine is rebuilt with backoff, up to MAX_RESTARTS times in a row (the count resets after
    HEALTHY_S of mining). A self-test mismatch is fatal: a GPU that computes wrong results is never retried."""

    MAX_RESTARTS = 5
    RESTART_BACKOFF_S = 5.0
    RESTART_BACKOFF_MAX_S = 120.0
    HEALTHY_S = 600.0

    def __init__(self, wid: int, dev, args, chain, watcher, sub, beneficiaries, stop: threading.Event,
                 plog: ProofLog | None = None, gate: threading.Event | None = None, engine_factory=None):
        super().__init__(daemon=True, name=f"gpu{wid}")
        self.wid, self.dev, self.args, self.chain, self.watcher, self.sub = wid, dev, args, chain, watcher, sub
        self.beneficiaries, self.stop = beneficiaries, stop
        self.plog, self.gate = plog or ProofLog(None), gate
        self.engine_factory = engine_factory or (lambda: open_engine(args, dev, chain.table_size))
        self.tel = Telemetry(dev.name, dev.index)
        self.hashrate, self.found, self.hashes, self.overflow = 0.0, 0, 0, 0
        self.thermal_duty, self._thermal_logged = 1.0, 0.0  # throttling that keeps the GPU under --max-temp
        self.reading, self.error, self.engine_name, self.epoch, self.difficulty = None, None, "-", None, 0
        self.restarts, self.fatal, self.gave_up, self.paused = 0, False, False, False

    def tag(self) -> str:
        return f"[{self.wid}:{self.dev.backend}:{self.dev.index}]"

    def run(self) -> None:
        while not self.stop.is_set():
            t0 = time.time()
            try:
                self._mine()
                return
            except selftest.SelfTestError as exc:
                self.error, self.fatal = exc, True
                self.plog.write(kind="worker-error", device=self.tag(), name=self.dev.name, error=str(exc)[:300],
                                fatal=True, reason="self-test mismatch")
                log(f"{self.tag()} FATAL: {self.dev.name} computed a result that does not match the CPU reference "
                    f"({exc}). Mining on this GPU has stopped and will not be retried, because its results cannot be "
                    f"trusted. Update the GPU driver and run `{prog_name()} selftest`.")
                return
            except Exception as exc:
                self.error = exc
                if time.time() - t0 >= self.HEALTHY_S:
                    self.restarts = 0
                self.restarts += 1
                give_up = self.restarts > self.MAX_RESTARTS
                self.plog.write(kind="worker-error", device=self.tag(), name=self.dev.name, error=str(exc)[:300],
                                restart=self.restarts, fatal=give_up)
                if give_up:
                    self.gave_up = True
                    log(f"{self.tag()} worker stopped after {self.MAX_RESTARTS} restarts: {str(exc)[:300]}")
                    return
                wait = min(self.RESTART_BACKOFF_S * 2 ** (self.restarts - 1), self.RESTART_BACKOFF_MAX_S)
                log(f"{self.tag()} worker error: {str(exc)[:300]}; rebuilding the engine in {wait:.0f}s "
                    f"(restart {self.restarts}/{self.MAX_RESTARTS})")
                self.stop.wait(wait)

    def _wait_gate(self) -> bool:
        """Blocks while mining is paused (gas wallet empty). Returns False if asked to stop."""
        if self.gate is None or self.gate.is_set():
            return True
        self.paused = True
        while not self.gate.wait(1.0):
            if self.stop.is_set():
                return False
        self.paused = False
        return True

    def _mine(self) -> None:
        args, chain = self.args, self.chain
        engine = None
        self.epoch = None  # a new engine has no table yet
        try:
            engine = self.engine_factory()
            self.engine_name = type(engine).__name__
            nonce = (self.wid << 59) | secrets.randbits(58)
            jobs, last_rotate, who, epoch_difficulty, tuned = {}, 0.0, 0, None, False
            while not self.stop.is_set():
                if not self._wait_gate():
                    return
                fresh = self.watcher.latest()
                if fresh is None:
                    if self.epoch is None:
                        time.sleep(1)
                        continue
                else:
                    new_epoch = next(iter(fresh.values())).epoch
                    if new_epoch != self.epoch:
                        jobs, self.epoch = fresh, None
                        secs = engine.build_table(new_epoch, log=log)
                        log(f"{self.tag()} epoch {new_epoch}: table built in {secs:.2f}s")
                        selftest.check_engine(engine, new_epoch, samples=8, log=lambda m: None)
                        self.epoch = new_epoch
                        if not tuned:  # each engine (also a rebuilt one) sizes its own batch
                            rate, tuned = engine.autotune(), True
                            if not self.hashrate:
                                self.hashrate = rate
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
                    epoch_difficulty = max(job.min_difficulty, int(self.hashrate * args.duty * self.thermal_duty * chain.epoch_length / args.submissions_per_epoch), 1)
                    epoch_difficulty = min(epoch_difficulty, MAX_DIFFICULTY)
                self.difficulty = difficulty = epoch_difficulty
                header = job.header(difficulty)

                self.reading = reading = self.tel.read()
                temp = reading.temperature_c if args.max_temp else None
                if temp is not None and temp >= args.max_temp + 5:  # throttling isn't holding it: full stop to cool
                    log(f"{self.tag()} GPU at {temp}C, well over the {args.max_temp}C limit; pausing until {args.max_temp - 5}C")
                    while (rd := self.tel.read()).temperature_c is not None and rd.temperature_c > args.max_temp - 5:
                        time.sleep(2)
                    self.thermal_duty = min(self.thermal_duty, 0.5)
                elif temp is not None:
                    self.thermal_duty = thermal_step(self.thermal_duty, temp, args.max_temp)
                    if self.thermal_duty < 1.0 and time.time() - self._thermal_logged > 60:
                        self._thermal_logged = time.time()
                        log(f"{self.tag()} GPU at {temp}C (limit {args.max_temp}C): mining at {self.thermal_duty:.0%} of the time "
                            f"to stay under it. Better cooling (plugged in, raised, vents clear) gives more hashrate.")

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
                d = args.duty * self.thermal_duty
                if d < 1.0:
                    time.sleep(r.seconds * (1 - d) / d)
        finally:
            if engine is not None:
                try:
                    engine.destroy()
                except Exception as exc:
                    log(f"{self.tag()} releasing the engine failed: {exc}")


def thermal_step(duty: float, temp: float, limit: float, floor: float = 0.3) -> float:
    """Duty-cycle controller that holds a hot GPU just under `limit` instead of stopping and starting it:
    at or above the limit the duty drops by 15% (not below `floor`); 3 C under it, it recovers 5% a batch."""
    if temp >= limit:
        return max(floor, duty * 0.85)
    if temp <= limit - 3:
        return min(1.0, duty + 0.05)
    return duty


def dashboard_lines(args) -> list[str]:
    """Where to follow this miner on the website, and which wallet to connect there (empty without --dashboard)."""
    site = (getattr(args, "dashboard", "") or "").rstrip("/")
    payout = (getattr(args, "beneficiary", "") or "").split(",")[0].strip()
    if not site or not payout:
        return []
    return [f"dashboard: {site}/#/miner/{payout}",
            f"to claim, withdraw or refill gas: open {site}/#/portfolio and connect your payout wallet {payout}"]


def supervise(workers: list, sub, args, poll: float = 1.0) -> str:
    """Prints status until the duration ends ("duration") or every worker has stopped ("workers-stopped")."""
    t_start = last_status = last_note = time.time()
    while args.duration <= 0 or time.time() - t_start < args.duration:
        time.sleep(poll)
        if all(not w.is_alive() for w in workers):
            return "workers-stopped"
        if time.time() - last_note > 3600:  # remind once an hour where to follow and manage the rewards
            last_note = time.time()
            for line in dashboard_lines(args):
                log(line)
        if time.time() - last_status > args.status_every:
            last_status = time.time()
            total = sum(w.hashrate * args.duty * w.thermal_duty for w in workers if w.is_alive() and not w.paused)
            per = " ".join(f"{w.tag()}{w.engine_name[:4]} {w.hashrate / 1e6:.2f}" for w in workers)
            rd = workers[0].reading.short() if workers[0].reading else ""
            paused = " | PAUSED: gas wallet empty" if any(w.paused for w in workers) else ""
            hot = min((w.thermal_duty for w in workers), default=1.0)
            paused += f" | heat throttle {hot:.0%}" if hot < 1.0 else ""
            log(f"{total / 1e6:6.2f} MH/s total ({per}) | found {sum(w.found for w in workers)} accepted {sub.accepted} "
                f"rejected {sub.rejected} stale {sub.stale} | {rd}{paused}")
    return "duration"


def finish_session(workers: list, sub, stop: threading.Event, reason: str, args=None) -> None:
    """Stops the workers, sends queued proofs and prints the summary. Exits non-zero if every worker died."""
    stop.set()
    for w in workers:
        w.join(timeout=60)
    if reason == "duration":
        log("duration reached; waiting for queued submissions")
    else:
        log("all GPU workers have stopped; sending any queued proofs")
    while (not sub.q.empty() or sub.busy) and sub.is_alive():
        time.sleep(1)
    for w in workers:
        log(f"{w.tag()} {w.engine_name}: {w.hashes:,} hashes, found {w.found}, overflow {w.overflow}, "
            f"restarts {w.restarts}, error {w.error!r}")
    if sub.gas:
        log(f"session: found {sum(w.found for w in workers)}, accepted {sub.accepted}, rejected {sub.rejected}, "
            f"stale {sub.stale}; submit gas min {min(sub.gas):,} / avg {sum(sub.gas) // len(sub.gas):,} / max {max(sub.gas):,}")
    for line in dashboard_lines(args):
        log(line)
    if reason != "duration":
        why = ";".join(f"{w.tag()} {w.dev.name}: {'self-test mismatch, ' if w.fatal else ''}{str(w.error)[:160]}"
                        for w in workers)
        sys.exit(scrub(f"Mining stopped: every GPU worker has stopped ({why}). The details are above and in the "
                       f"proof log (proofminer-log.jsonl in the packaged miner)."))


def check_beneficiaries(chain, beneficiaries: list[str]) -> list[str]:
    """Checks the addresses as typed (a wrong checksum is a typo) and returns them checksummed. Refuses the zero
    address, the protocol contracts and the gas wallet; warns about contracts (a pool payout contract is a
    legitimate beneficiary from the command line)."""
    from .payout import PayoutError, check_payout, is_delegated_eoa, protocol_addresses

    forbidden = protocol_addresses(chain.w3, chain.address, chain.account.address if chain.account else None)
    out = []
    for b in beneficiaries:
        try:
            addr = check_payout(b, forbidden)
        except PayoutError as exc:
            sys.exit(f"beneficiary {b}: {exc}")
        code = bytes(chain.w3.eth.get_code(addr))
        if code and not is_delegated_eoa(code):
            log(f"WARNING: beneficiary {addr} is a smart contract. Rewards credited to it can only be withdrawn by "
                f"that contract. Use a wallet you can sign with unless this is a pool payout contract.")
        out.append(addr)
    return out


def cmd_mine(args) -> None:
    from .chain import Chain

    key = load_key(args.key_env)
    if not key:
        sys.exit(f"set {args.key_env} (environment or .env) to a gas-only submitter key")
    chain = Chain(args.rpc, args.contract, key, args.block_tag, on_warning=log)
    del key
    beneficiaries = check_beneficiaries(chain, [b.strip() for b in args.beneficiary.split(",")])
    devices = resolve_devices(args)
    plog = ProofLog(args.proof_log)
    names = ", ".join(f"{d.backend}:{d.index} {d.name}" for d in devices)
    log(f"ProofMint miner | {len(devices)} device(s): {names} | chain {chain.chain_id} | RPC {chain.rpc_display} | "
        f"contract {chain.address} | job tag '{chain.block_tag}'")
    log(f"beneficiaries {', '.join(beneficiaries)} | submitter {chain.account.address} | {table_desc(chain.table_size)} | "
        f"epoch {chain.epoch_length}s + grace {chain.grace}s")

    while True:
        try:
            if chain.current_epoch() >= 0:
                break
            wait = chain.genesis - chain.now()
            log(f"mining starts at {time.strftime('%H:%M:%S', time.localtime(chain.genesis))} (in {wait}s); waiting")
        except Exception as exc:  # keep waiting through RPC trouble instead of exiting before the start
            wait = 15
            log(f"cannot read the chain clock ({scrub(str(exc))[:160]}); retrying in 15 s")
        time.sleep(min(max(wait, 1), 15))

    # Memory pre-flight per physical GPU (host commit counts every table: the driver backs each with commit).
    listings = {b: backends.list_devices(b) for b in {d.backend for d in devices}}
    for d, ordinal, tables in memory_plan(devices, listings):
        require_memory(args, d, chain.table_size, ordinal=ordinal, gpu_tables=tables, host_tables=len(devices))
    sub = Submitter(chain, plog)
    if args.auto_claim:
        claimer = AutoClaimer(chain, beneficiaries, plog, args.claim_every * 3600)
        sub.on_accept = claimer.note
        claimer.start()
        log(f"auto-claim on: finished epochs are claimed every {args.claim_every:g} h (about $0.01 of gas per claim)")
    sub.start()
    gate = threading.Event()
    gas_watch = GasWatch(chain, plog, gate)
    gas_watch.check_once()
    gas_watch.start()
    watcher = JobWatcher(chain, beneficiaries, args.tip_bps, plog)
    watcher.start()
    stop = threading.Event()
    workers = [DeviceWorker(i, d, args, chain, watcher, sub, beneficiaries, stop, plog=plog, gate=gate)
               for i, d in enumerate(devices)]
    for w in workers:
        w.start()
        time.sleep(2)  # stagger context creation and table builds
    for line in dashboard_lines(args):
        log(line)
    reason = supervise(workers, sub, args)
    finish_session(workers, sub, stop, reason, args)


def cmd_claim(args) -> None:
    from .chain import Chain, ClaimWouldRevert, NothingToClaim

    key = load_key(args.key_env)
    chain = Chain(args.rpc, args.contract, key)
    del key
    plog = ProofLog(args.proof_log)
    f = chain.mining.functions
    failed = False
    for who in (Web3.to_checksum_address(b) for b in args.beneficiary.split(",")):
        epochs = chain.claimable_epochs(who)
        if not epochs:
            log(f"{who}: nothing to claim yet")
            continue
        before = chain.lots.functions.credited(who).call() if chain.lots else chain.balance(who)
        try:
            rcpt = chain.claim_many(epochs, who)
        except NothingToClaim:
            log(f"{who}: already claimed")
            continue
        except ClaimWouldRevert as exc:
            log(f"{who}: {exc}")
            failed = True
            continue
        done = [e for e in epochs if f.claimed(e, who).call()]
        gained = (chain.lots.functions.credited(who).call() if chain.lots else chain.balance(who)) - before
        plog.write(kind="claim", account=who, epochs=done, amount=str(gained), tx=_tx(rcpt),
                   block=rcpt["blockNumber"], gasUsed=rcpt["gasUsed"], status=rcpt["status"])
        if rcpt["status"] != 1:
            log(f"{who}: claim transaction reverted (tx {_tx(rcpt)})")
            failed = True
            continue
        sym = chain.token.functions.symbol().call()
        if chain.lots:
            sym += f" entitlement credited to MiningLots (use `{prog_name()} lots issue` or `{prog_name()} lots withdraw`)"
        log(f"{who}: claimed epochs {done}: +{Web3.from_wei(gained, 'ether')} {sym} "
            f"(balance {Web3.from_wei(chain.balance(who), 'ether')}, gas {rcpt['gasUsed']:,}, tx {_tx(rcpt)})")
    if failed:
        sys.exit(1)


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
    p = argparse.ArgumentParser(prog=prog_name(), description="ProofMint GPU miner (prototype)")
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
        c.add_argument("--proof-log", help="append JSON lines with every tx hash and worker error to this file")
        c.add_argument("--key-env", default="PROOFMINT_SUBMITTER_KEY", help="env var with the gas key (one per PC)")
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
            c.add_argument("--devices", help="devices to mine on: 0 | 0,1 | all (discrete GPUs) | cuda:0,opencl:0 "
                                             "(default: --device)")
            c.add_argument("--status-every", type=float, default=10)
            c.add_argument("--dashboard", default="", help="website to show as this miner's dashboard (the packaged app sets it)")
            c.add_argument("--auto-claim", action="store_true", help="claim finished epochs automatically (submitter pays gas)")
            c.add_argument("--claim-every", type=float, default=6, help="auto-claim batching interval in hours")

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
