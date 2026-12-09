"""Miner runtime robustness, without a GPU: device workers with fake engines (M-2), proof submission with a
locally tracked nonce, retries and shared-key detection on a local anvil node (M-3), the gas watch (M-3),
device selection and per-device memory pre-flight (M-5), auto-claim (M-6) and openEpoch retries (M-7).
Keys are throwaway accounts created here and funded with anvil_setBalance."""
from __future__ import annotations

import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from eth_account import Account
from web3 import Web3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "miner"))
sys.path.insert(0, str(ROOT / "tools"))

from proofminer import __main__ as cli  # noqa: E402
from proofminer import backends, preflight, selftest  # noqa: E402
from proofminer.chain import (SHARED_KEY_WARNING, Chain, ClaimWouldRevert, Job, NothingToClaim,  # noqa: E402
                              Sender)
from proofminer.engine import SearchResult  # noqa: E402
from proofminer.payout import PayoutError, check_payout, protocol_addresses  # noqa: E402
from proofminer.telemetry import Reading  # noqa: E402

ALICE = Account.create().address
TX_HASH = bytes(32)


def wait_for(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


# == fakes ===========================================================================================
class FakeTelemetry:
    def __init__(self, *a, **k):
        pass

    def read(self):
        return Reading()


class FakeEngine:
    """Canned engine: optional failure in build_table or search; returns one nonce per search."""

    def __init__(self, fail_build=None, fail_search=None):
        self.fail_build, self.fail_search = fail_build, fail_search
        self.batch, self.destroyed, self.searches = 1024, False, 0

    def build_table(self, height, log=None):
        if self.fail_build:
            raise self.fail_build
        return 0.01

    def autotune(self):
        return 0  # keeps the epoch difficulty at the job minimum (1), so every canned nonce passes the CPU check

    def search(self, header, target, nonce):
        if self.fail_search:
            raise self.fail_search
        self.searches += 1
        time.sleep(0.005)
        return SearchResult([nonce], 1024, 0.005)

    def destroy(self):
        self.destroyed = True


class FakeWatcher:
    def __init__(self, epoch=3):
        job = Job(epoch, bytes(32), 1, 10**10, 31337, "0x" + "11" * 20, ALICE, 0)
        self.jobs = {ALICE: job}

    def latest(self):
        return self.jobs


class FakeSub:
    def __init__(self):
        self.q = queue.Queue()
        self.busy, self.accepted, self.rejected, self.stale, self.gas = False, 0, 0, 0, []

    def is_alive(self):
        return True


class MemLog(cli.ProofLog):
    def __init__(self):
        super().__init__(None)
        self.records = []

    def write(self, **rec):
        self.records.append(rec)


def _args(**kw):
    base = dict(rotate_seconds=30, submissions_per_epoch=2.0, max_temp=0, duty=1.0, tip_bps=0, backend="opencl",
                duration=0, status_every=999, device=0, devices=None, skip_preflight=False)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture
def worker_env(monkeypatch):
    monkeypatch.setattr(cli, "Telemetry", FakeTelemetry)
    checks = []
    monkeypatch.setattr(cli.selftest, "check_engine", lambda engine, height, **kw: checks.append(height))
    monkeypatch.setattr(cli.DeviceWorker, "RESTART_BACKOFF_S", 0.01)
    chain = SimpleNamespace(table_size=1 << 10, epoch_length=60)
    dev = backends.Device("opencl", 0, "Fake GPU", None)
    return SimpleNamespace(chain=chain, dev=dev, checks=checks)


def _worker(env, factory, plog=None, gate=None):
    stop = threading.Event()
    w = cli.DeviceWorker(0, env.dev, _args(), env.chain, FakeWatcher(), FakeSub(), [ALICE], stop,
                         plog=plog or MemLog(), gate=gate, engine_factory=factory)
    return w, stop


# == M-2: device workers ==============================================================================
def test_worker_restarts_with_new_engine_after_error(worker_env):
    engines = [FakeEngine(fail_search=RuntimeError("CL_OUT_OF_RESOURCES")), FakeEngine()]
    made = []

    def factory():
        made.append(engines[len(made)])
        return made[-1]

    plog = MemLog()
    w, stop = _worker(worker_env, factory, plog)
    w.start()
    assert wait_for(lambda: w.sub.q.qsize() >= 2)
    stop.set()
    w.join(5)
    assert not w.is_alive()
    assert len(made) == 2 and made[0].destroyed and made[1].destroyed  # failed engine released, rebuilt once
    assert w.restarts == 1 and not w.fatal and not w.gave_up and w.found >= 2
    errs = [r for r in plog.records if r["kind"] == "worker-error"]
    assert errs and "CL_OUT_OF_RESOURCES" in errs[0]["error"] and errs[0]["fatal"] is False and errs[0]["restart"] == 1
    job, beneficiary, tip, nonce, difficulty = w.sub.q.get_nowait()
    assert beneficiary == ALICE and difficulty == 1  # difficulty fixed per epoch at the job minimum here


def test_worker_self_test_mismatch_is_fatal_and_not_retried(worker_env, monkeypatch, capsys):
    def bad_check(engine, height, **kw):
        raise selftest.SelfTestError("hit mismatch at nonce 7")

    monkeypatch.setattr(cli.selftest, "check_engine", bad_check)
    made = []
    plog = MemLog()
    w, stop = _worker(worker_env, lambda: made.append(FakeEngine()) or made[-1], plog)
    w.start()
    w.join(5)
    assert not w.is_alive() and w.fatal and len(made) == 1 and made[0].destroyed and made[0].searches == 0
    rec = [r for r in plog.records if r["kind"] == "worker-error"]
    assert len(rec) == 1 and rec[0]["fatal"] is True and "mismatch" in rec[0]["error"]
    out = capsys.readouterr().out
    assert "FATAL" in out and "will not be retried" in out


def test_worker_gives_up_after_restart_limit(worker_env, monkeypatch):
    monkeypatch.setattr(cli.DeviceWorker, "MAX_RESTARTS", 2)
    made = []
    plog = MemLog()
    w, stop = _worker(worker_env, lambda: made.append(FakeEngine(fail_build=RuntimeError("driver reset"))) or made[-1], plog)
    w.start()
    w.join(10)
    assert not w.is_alive() and w.gave_up and not w.fatal
    assert len(made) == 3 and all(e.destroyed for e in made)
    errs = [r for r in plog.records if r["kind"] == "worker-error"]
    assert [r["restart"] for r in errs] == [1, 2, 3] and [r["fatal"] for r in errs] == [False, False, True]


def test_worker_engine_factory_error_is_restarted(worker_env):
    calls = []

    def factory():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("clCreateContext failed")
        return FakeEngine()

    w, stop = _worker(worker_env, factory)
    w.start()
    assert wait_for(lambda: w.sub.q.qsize() >= 1)
    stop.set()
    w.join(5)
    assert len(calls) == 2 and w.restarts == 1


def test_worker_pauses_while_gate_closed(worker_env):
    gate = threading.Event()
    eng = FakeEngine()
    w, stop = _worker(worker_env, lambda: eng, gate=gate)
    w.start()
    assert wait_for(lambda: w.paused)
    time.sleep(0.2)
    assert eng.searches == 0
    gate.set()
    assert wait_for(lambda: eng.searches > 0)
    assert not w.paused
    stop.set()
    w.join(5)


class DeadWorker:
    def __init__(self, i, error, fatal=False):
        self.i, self.error, self.fatal = i, error, fatal
        self.dev = SimpleNamespace(name=f"GPU {i}", backend="opencl", index=i)
        self.engine_name, self.hashes, self.found, self.overflow, self.restarts = "GpuEngine", 0, 0, 0, 5
        self.hashrate, self.paused, self.reading = 0.0, False, None

    def tag(self):
        return f"[{self.i}:opencl:{self.i}]"

    def is_alive(self):
        return False

    def join(self, timeout=None):
        pass


def test_all_workers_dead_exits_nonzero_with_clear_message(capsys):
    workers = [DeadWorker(0, RuntimeError("driver reset")), DeadWorker(1, selftest.SelfTestError("bad hit"), fatal=True)]
    sub = FakeSub()
    reason = cli.supervise(workers, sub, _args(), poll=0.01)
    assert reason == "workers-stopped"
    with pytest.raises(SystemExit) as exc:
        cli.finish_session(workers, sub, threading.Event(), reason)
    msg = str(exc.value.code)
    assert "every GPU worker has stopped" in msg and "driver reset" in msg and "self-test mismatch" in msg
    out = capsys.readouterr().out
    assert "duration reached" not in out and "all GPU workers have stopped" in out


def test_duration_end_is_logged_as_duration_and_exits_cleanly(capsys):
    class Alive(DeadWorker):
        def is_alive(self):
            return True

    workers = [Alive(0, None)]
    reason = cli.supervise(workers, FakeSub(), _args(duration=0.05), poll=0.01)
    assert reason == "duration"
    cli.finish_session(workers, FakeSub(), threading.Event(), reason)  # no SystemExit
    assert "duration reached" in capsys.readouterr().out


# == M-3: submission (anvil) =========================================================================
def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def anvil():
    if not shutil.which("anvil"):
        pytest.skip("anvil required")
    port = _port()
    proc = subprocess.Popen(["anvil", "--port", str(port), "--silent"])
    rpc = f"http://127.0.0.1:{port}"
    w3 = Web3(Web3.HTTPProvider(rpc))
    for _ in range(200):
        if w3.is_connected():
            break
        time.sleep(0.1)
    try:
        yield SimpleNamespace(w3=w3, rpc=rpc)
    finally:
        proc.terminate()
        proc.wait(10)


def _funded(w3, eth=10):
    acct = Account.create()
    w3.provider.make_request("anvil_setBalance", [acct.address, hex(eth * 10**18)])
    return acct


class Transfer:
    """Stands in for a contract function: a 1 wei transfer."""

    def __init__(self, to=None):
        self.to = to or Account.create().address

    def build_transaction(self, params):
        tx = dict(params)
        tx.pop("from", None)
        tx.update(to=self.to, value=1, data=b"")
        return tx


def _external_send(w3, acct, nonce):
    tx = {"to": acct.address, "value": 0, "gas": 21_000, "gasPrice": w3.eth.gas_price, "nonce": nonce,
          "chainId": w3.eth.chain_id}
    h = w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction)
    assert w3.eth.wait_for_transaction_receipt(h)["status"] == 1


def _sender(w3, acct):
    warnings, sleeps = [], []
    s = Sender(w3, acct, w3.eth.chain_id, on_warning=warnings.append, sleep=sleeps.append)
    return s, warnings, sleeps


def test_sender_tracks_nonce_locally_when_pending_count_is_stale(anvil, monkeypatch):
    w3 = anvil.w3
    acct = _funded(w3)
    s, warnings, _ = _sender(w3, acct)
    assert s.send(Transfer(), 21_000)["status"] == 1
    real = w3.eth.get_transaction_count
    monkeypatch.setattr(w3.eth, "get_transaction_count", lambda a, tag="latest": 0 if tag == "pending" else real(a, tag))
    for _ in range(2):  # a lagging load-balanced node keeps answering 0; the local nonce keeps us right
        assert s.send(Transfer(), 21_000)["status"] == 1
    assert real(acct.address) == 3 and s._nonce == 3 and not warnings


def test_sender_detects_shared_gas_key(anvil):
    w3 = anvil.w3
    acct = _funded(w3)
    s, warnings, _ = _sender(w3, acct)
    s.send(Transfer(), 21_000)
    _external_send(w3, acct, 1)  # another miner with the same key
    assert s.check_shared_key() is True
    assert warnings == [SHARED_KEY_WARNING] and "one gas wallet per PC" in warnings[0]
    assert s.send(Transfer(), 21_000)["status"] == 1  # continues with the right nonce
    _external_send(w3, acct, 3)
    assert s.send(Transfer(), 21_000)["status"] == 1  # jump seen in the pending count before sending
    assert s.shared_key_warnings == 2 and w3.eth.get_transaction_count(acct.address) == 5


def test_sender_nonce_too_low_resyncs_and_retries(anvil, monkeypatch):
    w3 = anvil.w3
    acct = _funded(w3)
    s, warnings, _ = _sender(w3, acct)
    s.send(Transfer(), 21_000)
    _external_send(w3, acct, 1)  # nonce 1 taken behind our back
    real = w3.eth.get_transaction_count
    monkeypatch.setattr(w3.eth, "get_transaction_count", lambda a, tag="latest": 1 if tag == "pending" else real(a, tag))
    rc = s.send(Transfer(), 21_000)  # first try uses nonce 1: "nonce too low" -> resync -> nonce 2
    assert rc["status"] == 1 and w3.eth.get_transaction(rc["transactionHash"])["nonce"] == 2
    assert s.retries >= 1 and s.shared_key_warnings >= 1 and warnings


def test_sender_already_known_checks_receipt_by_hash(anvil, monkeypatch):
    w3 = anvil.w3
    acct = _funded(w3)
    s, warnings, _ = _sender(w3, acct)
    real = w3.eth.send_raw_transaction
    state = {"n": 0}

    def lost_ack(raw):
        state["n"] += 1
        h = real(raw)
        if state["n"] == 1:
            raise ValueError({"code": -32000, "message": "already known"})
        return h

    monkeypatch.setattr(w3.eth, "send_raw_transaction", lost_ack)
    rc = s.send(Transfer(), 21_000)
    assert rc["status"] == 1 and state["n"] == 1 and s._nonce == 1
    assert s.send(Transfer(), 21_000)["status"] == 1
    assert w3.eth.get_transaction_count(acct.address) == 2 and not warnings


def test_sender_retries_transient_errors_with_backoff(anvil, monkeypatch):
    w3 = anvil.w3
    acct = _funded(w3)
    s, warnings, sleeps = _sender(w3, acct)
    real = w3.eth.send_raw_transaction
    fails = {"left": 2}

    def flaky(raw):
        if fails["left"]:
            fails["left"] -= 1
            raise requests.exceptions.ConnectionError("Max retries exceeded")
        return real(raw)

    monkeypatch.setattr(w3.eth, "send_raw_transaction", flaky)
    assert s.send(Transfer(), 21_000, deadline=time.time() + 60)["status"] == 1
    assert s.retries == 2 and sleeps == [1.0, 2.0] and w3.eth.get_transaction_count(acct.address) == 1


def test_sender_lost_response_does_not_duplicate(anvil, monkeypatch):
    w3 = anvil.w3
    acct = _funded(w3)
    s, warnings, _ = _sender(w3, acct)
    real = w3.eth.send_raw_transaction
    state = {"n": 0}

    def reached_node_then_timeout(raw):
        state["n"] += 1
        h = real(raw)
        if state["n"] == 1:
            raise requests.exceptions.ReadTimeout("read timed out")
        return h

    monkeypatch.setattr(w3.eth, "send_raw_transaction", reached_node_then_timeout)
    rc = s.send(Transfer(), 21_000)
    assert rc["status"] == 1 and w3.eth.get_transaction_count(acct.address) == 1 and s._nonce == 1
    assert not warnings  # our own transaction, found by hash: not another miner


def test_sender_stops_retrying_when_window_closes(anvil, monkeypatch):
    w3 = anvil.w3
    acct = _funded(w3)
    s, _, sleeps = _sender(w3, acct)
    calls = []

    def down(raw):
        calls.append(1)
        raise requests.exceptions.ConnectionError("connection refused")

    monkeypatch.setattr(w3.eth, "send_raw_transaction", down)
    with pytest.raises(requests.exceptions.ConnectionError):
        s.send(Transfer(), 21_000, deadline=time.time() + 0.5)
    assert len(calls) == 1 and sleeps == []
    calls.clear()
    with pytest.raises(requests.exceptions.ConnectionError):
        s.send(Transfer(), 21_000, deadline=time.time() + 5)
    assert sleeps == [1.0, 2.0, 4.0] and len(calls) == 4  # the next wait (8 s) would pass the 5 s window


def test_sender_does_not_retry_insufficient_funds(anvil):
    w3 = anvil.w3
    acct = Account.create()  # unfunded
    s, _, sleeps = _sender(w3, acct)
    with pytest.raises(Exception, match="(?i)insufficient funds"):
        s.send(Transfer(), 21_000)
    assert sleeps == [] and s.retries == 0


def test_submitter_passes_window_deadline_and_skips_stale():
    sent = []

    class C:
        grace = 20

        def now(self):
            return 1000

        def submit(self, epoch, b, tip, nonce, d, deadline=None):
            sent.append(deadline)
            return {"status": 1, "transactionHash": TX_HASH, "blockNumber": 1, "gasUsed": 100}

    sub = cli.Submitter(C(), MemLog())
    job = Job(0, bytes(32), 1, 1000 + 30, 56, "0x" + "11" * 20, ALICE, 0)  # closes at 1000+30+20-6
    t0 = time.time()
    sub.handle(job, ALICE, 0, 5, 1)
    assert sub.accepted == 1 and abs(sent[0] - (t0 + 44)) < 2
    stale = Job(0, bytes(32), 1, 1000 - 14, 56, "0x" + "11" * 20, ALICE, 0)
    sub.handle(stale, ALICE, 0, 6, 1)
    assert sub.stale == 1 and len(sent) == 1


# == M-3: gas watch ===================================================================================
class GasChain:
    def __init__(self):
        self.account = SimpleNamespace(address=ALICE)
        self.balance, self.cost, self.shared_checks = 10, 100, 0

    def gas_balance(self):
        return self.balance

    def submit_cost(self):
        return self.cost

    def check_shared_key(self):
        self.shared_checks += 1
        return False


def test_gas_watch_pauses_when_empty_and_resumes_when_funded(capsys):
    chain, gate, plog = GasChain(), threading.Event(), MemLog()
    gw = cli.GasWatch(chain, plog, gate)
    gw.check_once()
    assert not gate.is_set()
    out = capsys.readouterr().out
    assert f"gas wallet empty, send BNB to {ALICE}" in out and "paused" in out
    gw.check_once()  # still empty: no repeated message
    assert "gas wallet empty" not in capsys.readouterr().out
    chain.balance = 100
    gw.check_once()
    assert gate.is_set() and "mining resumes" in capsys.readouterr().out
    assert [r["kind"] for r in plog.records] == ["gas-empty", "gas-funded"] and chain.shared_checks == 3


# == M-5: devices =====================================================================================
class P:
    def __init__(self, name):
        self.name = name


class D:
    def __init__(self, name, platform, mem=6 << 30, unified=False, nv=None):
        self.name, self.platform, self.global_mem_size, self.host_unified_memory = name, P(platform), mem, unified
        if nv:
            self.pci_bus_id_nv, self.pci_slot_id_nv = nv


GTX = "NVIDIA GeForce GTX 1660 SUPER"


def test_dedupe_drops_openclon12_copy_of_vendor_gpu():
    native, on12 = D(GTX, "NVIDIA CUDA", nv=(1, 0)), D(GTX, "OpenCLOn12", mem=(6 << 30) - 4096)
    assert backends.dedupe_opencl([on12, native]) == [native]
    assert backends.dedupe_opencl([native, on12]) == [native]


def test_dedupe_keeps_two_identical_cards_and_matches_pci_ids():
    a, b = D(GTX, "NVIDIA CUDA", nv=(1, 0)), D(GTX, "NVIDIA CUDA", nv=(2, 0))
    assert backends.dedupe_opencl([a, b]) == [a, b]  # same platform: two physical cards
    c, d = D(GTX, "NVIDIA CUDA"), D(GTX, "NVIDIA CUDA")
    assert backends.dedupe_opencl([c, d]) == [c, d]  # no PCI id, same platform: still two cards
    same, other = D(GTX, "Other ICD", nv=(1, 0)), D(GTX, "Other ICD", nv=(2, 0))
    assert backends.dedupe_opencl([a, b, same, other]) == [a, b]  # PCI ids repeated on a second platform


def test_dedupe_without_pci_uses_name_and_memory():
    a, dup, diff = D("Radeon RX 6600", "AMD APP"), D("Radeon RX 6600", "Clover"), D("Radeon RX 6600", "Clover", mem=8 << 30)
    assert backends.dedupe_opencl([a, dup]) == [a]
    assert backends.dedupe_opencl([a, diff]) == [a, diff]


def test_list_devices_marks_integrated(monkeypatch):
    igpu, gtx = D("Intel(R) UHD Graphics 630", "Intel(R) OpenCL HD Graphics", unified=True), D(GTX, "NVIDIA CUDA", nv=(1, 0))
    monkeypatch.setattr(backends.opencl_engine, "list_devices", lambda: [igpu, gtx, D(GTX, "OpenCLOn12")])
    devs = backends.list_devices("opencl")
    assert [(d.index, d.name, d.integrated) for d in devs] == [(0, igpu.name, True), (1, GTX, False)]
    assert devs[1].pci == "0000:01:00.0"


def test_all_devices_skips_integrated_gpu_when_discrete_exists(monkeypatch, capsys):
    ig = backends.Device("opencl", 0, "Intel(R) UHD Graphics 630", None, integrated=True)
    gtx = backends.Device("opencl", 1, GTX, None)
    monkeypatch.setattr(backends, "list_devices", lambda b: [ig, gtx] if b == "opencl" else [])
    assert cli.resolve_devices(_args(devices="all")) == [gtx]
    assert "skipping integrated GPU" in capsys.readouterr().out
    monkeypatch.setattr(backends, "list_devices", lambda b: [ig] if b == "opencl" else [])
    assert cli.resolve_devices(_args(devices="all")) == [ig]  # only an iGPU: use it


def test_memory_plan_is_per_physical_gpu():
    g0, g1 = backends.Device("opencl", 0, GTX, None), backends.Device("opencl", 1, GTX, None)
    plan = cli.memory_plan([g0, g1], {"opencl": [g0, g1]})
    assert [(d.index, ordinal, tables) for d, ordinal, tables in plan] == [(0, 0, 1), (1, 1, 1)]
    c0 = backends.Device("cuda", 0, GTX, None)
    plan = cli.memory_plan([c0, g0], {"cuda": [c0], "opencl": [g0, g1]})  # one GPU through two backends
    assert [(d.backend, ordinal, tables) for d, ordinal, tables in plan] == [("cuda", 0, 2)]


def test_preflight_checks_each_gpu_against_its_own_table(monkeypatch):
    GIB = preflight.GIB
    monkeypatch.setattr(preflight, "gpu_memory", lambda name, ordinal=0: (6 * GIB, 3 * GIB))
    monkeypatch.setattr(preflight, "host_memory", lambda: preflight.HostMemory(16 * GIB, 8 * GIB, 32 * GIB, 6 * GIB))
    n = 1 << 26  # 2 GiB table
    assert preflight.check(n, GTX, 0, gpu_tables=1, host_tables=2).ok  # two GPUs: 3 GiB free each is enough
    res = preflight.check(n, GTX, 0, gpu_tables=2, host_tables=2)
    assert not res.ok and "VRAM" in res.problems[0]
    assert not preflight.check(n, GTX, 0, gpu_tables=1, host_tables=3).ok  # commit for 3 tables: 7 GiB > 6 GiB
    assert "table 2.00 GiB" in preflight.check(n, GTX).report()
    assert "2.00 GiB on the GPU, 32 bytes per element" in cli.table_desc(n)


def test_preflight_fits_a_4gb_laptop_gpu_with_2_33_gib_free(monkeypatch):
    # Field report: RTX 3050 Laptop (4 GB) with 2.33 GiB free was refused by the old 384 MiB margin. The miner's
    # measured overhead beyond the table is 53 MiB, so this card must pass; a card that can't hold the table must not.
    GIB, MIB = preflight.GIB, preflight.MIB
    monkeypatch.setattr(preflight, "host_memory", lambda: preflight.HostMemory(16 * GIB, 4 * GIB, 44 * GIB, 11 * GIB))
    n = 1 << 26
    monkeypatch.setattr(preflight, "gpu_memory", lambda name, ordinal=0: (4 * GIB, int(2.33 * GIB)))
    assert preflight.check(n, "NVIDIA GeForce RTX 3050 Laptop GPU", 0).ok
    monkeypatch.setattr(preflight, "gpu_memory", lambda name, ordinal=0: (4 * GIB, 2 * GIB + 50 * MIB))
    assert not preflight.check(n, "NVIDIA GeForce RTX 3050 Laptop GPU", 0).ok


# == M-6: auto-claim =================================================================================
class ClaimChain:
    genesis, epoch_length, grace, lots = 0, 60, 20, None

    def __init__(self, behaviour):
        self.claimed, self.bal, self.behaviour, self.sent = set(), 0, behaviour, []
        outer = self

        class Fns:
            @staticmethod
            def claimed(e, b):
                return SimpleNamespace(call=lambda: (e, b) in outer.claimed)

        self.mining = SimpleNamespace(functions=Fns)

    def now(self):
        return 100_000

    def balance(self, b):
        return self.bal

    def claim_many(self, epochs, b):
        self.sent.append(list(epochs))
        return self.behaviour(self, epochs, b)


def _rc(status):
    return {"status": status, "transactionHash": TX_HASH, "blockNumber": 7, "gasUsed": 90_000}


def _claimer(chain):
    plog = MemLog()
    c = cli.AutoClaimer(chain, [ALICE], plog, every=0)
    for e in (1, 2, 3):
        c.note(e, ALICE)
    return c, plog


def test_auto_claim_reverted_receipt_keeps_epochs():
    c, plog = _claimer(ClaimChain(lambda ch, eps, b: _rc(0)))
    c.claim_due(force=True)
    assert c.pending[ALICE] == {1, 2, 3} and plog.records[0]["status"] == 0 and c.claimed_total == 0


def test_auto_claim_removes_only_epochs_claimed_on_chain():
    def partial(ch, eps, b):
        ch.claimed.add((1, b))  # say epoch 2 and 3 were not settled by this transaction
        ch.bal += 5
        return _rc(1)

    chain = ClaimChain(partial)
    chain.claimed.add((3, ALICE))  # epoch 3 already claimed elsewhere: dropped, never sent
    c, plog = _claimer(chain)
    c.claim_due(force=True)
    assert chain.sent == [[1, 2]] and c.pending[ALICE] == {2}
    assert plog.records[0]["epochs"] == [1] and c.claimed_total == 5


def test_auto_claim_does_not_send_expected_failures_and_gives_up_eventually(capsys):
    def would_revert(ch, eps, b):
        raise ClaimWouldRevert("claiming epochs [1, 2, 3] would fail; no transaction sent")

    c, plog = _claimer(ClaimChain(would_revert))
    for _ in range(cli.AutoClaimer.MAX_FAILURES - 1):
        c.claim_due(force=True)
        assert c.pending[ALICE] == {1, 2, 3}
    assert not plog.records
    c.claim_due(force=True)
    assert c.pending[ALICE] == set() and "giving up" in capsys.readouterr().out


def test_auto_claim_nothing_to_claim():
    def nothing(ch, eps, b):
        for e in eps:
            ch.claimed.add((e, b))  # claimed by someone between the check and the estimate
        raise NothingToClaim("already claimed")

    c, plog = _claimer(ClaimChain(nothing))
    c.claim_due(force=True)
    assert c.pending[ALICE] == set() and not plog.records


# == M-7: openEpoch ===================================================================================
class OpenChain:
    def __init__(self, results, opened=False):
        self.results, self.opened, self.calls = list(results), opened, 0

    def epoch_opened(self, epoch):
        return self.opened

    def open_epoch(self):
        self.calls += 1
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_open_epoch_marked_only_after_successful_receipt():
    chain = OpenChain([requests.exceptions.ConnectionError("down"), _rc(0), _rc(1)])
    jw = cli.JobWatcher(chain, [ALICE], 0, MemLog())
    jw.try_open(5)
    assert jw._opened_for == -1 and jw._next_open > time.time() and jw._open_failures == 1
    first_wait = jw._next_open - time.time()
    jw.try_open(5)  # reverted receipt, epoch still not open
    assert jw._opened_for == -1 and jw._open_failures == 2 and jw._next_open - time.time() > first_wait
    jw.try_open(5)
    assert jw._opened_for == 5 and jw._open_failures == 0 and chain.calls == 3


def test_open_epoch_skipped_when_already_open():
    chain = OpenChain([], opened=True)
    jw = cli.JobWatcher(chain, [ALICE], 0, MemLog())
    jw.try_open(5)
    assert jw._opened_for == 5 and chain.calls == 0


def test_job_refresh_respects_open_backoff():
    class C(OpenChain):
        def current_epoch(self):
            return 4

        def job_snapshot(self, b, tip, verified):
            return None

    chain = C([requests.exceptions.ConnectionError("down")])
    jw = cli.JobWatcher(chain, [ALICE], 0, MemLog())
    jw.refresh()
    jw.refresh()  # inside the backoff window: no second attempt
    assert chain.calls == 1 and jw._opened_for == -1


# == U-1 and M-6 on a deployed system (anvil) ==========================================================
@pytest.fixture(scope="module")
def deployed(anvil):
    import deploy as deploy_tool

    w3 = anvil.w3
    dep = _funded(w3, 1000)
    rec = deploy_tool.deploy(w3, dep, "ci-lots")
    gas = _funded(w3, 10)
    chain = Chain(anvil.rpc, rec["ProofMining"], "0x" + bytes(gas.key).hex(), "latest")
    return SimpleNamespace(w3=w3, rec=rec, chain=chain, gas=gas, dep=dep)


def test_protocol_addresses_and_contract_code_are_refused(deployed):
    w3, chain = deployed.w3, deployed.chain
    forbidden = protocol_addresses(w3, chain.address, deployed.gas.address)
    expected = {chain.address, chain.token.address, chain.lots.address, deployed.gas.address}
    assert {a.lower() for a in expected} == set(forbidden)
    for a in expected:
        with pytest.raises(PayoutError):
            check_payout(a, forbidden, w3.eth.get_code)
    # any contract: a tiny one deployed here
    tx = {"data": "0x600a600c600039600a6000f3602a60005260206000f3", "gas": 100_000, "gasPrice": w3.eth.gas_price,
          "nonce": w3.eth.get_transaction_count(deployed.dep.address), "chainId": w3.eth.chain_id, "value": 0}
    rc = w3.eth.wait_for_transaction_receipt(w3.eth.send_raw_transaction(deployed.dep.sign_transaction(tx).raw_transaction))
    with pytest.raises(PayoutError, match="smart contract"):
        check_payout(rc["contractAddress"], forbidden, w3.eth.get_code)
    wallet = Account.create().address
    assert check_payout(wallet, forbidden, w3.eth.get_code) == wallet
    w3.provider.make_request("anvil_setCode", [wallet, "0xef0100" + "22" * 20])  # EIP-7702 smart-account wallet
    assert check_payout(wallet, forbidden, w3.eth.get_code) == wallet


def test_claim_many_never_sends_a_transaction_expected_to_fail(deployed):
    w3, chain = deployed.w3, deployed.chain
    alice = Account.create().address
    assert chain.open_epoch()["status"] == 1 and chain.epoch_opened(0)
    assert chain.submit(0, alice, 0, 1, 1)["status"] == 1
    w3.provider.make_request("evm_increaseTime", [85])  # epoch 0 final; epoch 1 not yet
    w3.provider.make_request("evm_mine", [])
    sent_before = w3.eth.get_transaction_count(deployed.gas.address)
    rc = chain.claim_many([0, 1], alice)  # epoch 1 would revert: dropped before sending
    assert rc["status"] == 1 and chain.mining.functions.claimed(0, alice).call()
    assert not chain.mining.functions.claimed(1, alice).call()
    assert w3.eth.get_transaction_count(deployed.gas.address) == sent_before + 1
    with pytest.raises(NothingToClaim):
        chain.claim_many([0], alice)
    with pytest.raises(ClaimWouldRevert):
        chain.claim_many([1], alice)
    assert w3.eth.get_transaction_count(deployed.gas.address) == sent_before + 1  # nothing more was sent
    assert chain.gas_balance() > chain.submit_cost() > 0


# == final review: RPC hiccups must not stop auto-claim or drop proofs ===============================
def test_auto_claim_loop_survives_a_failing_check(monkeypatch, capsys):
    class Stop(Exception):
        pass

    c, _ = _claimer(ClaimChain(lambda ch, eps, b: _rc(1)))
    calls = []

    def flaky(force=False):
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("429 Too Many Requests")

    sleeps = []

    def fake_sleep(_):
        sleeps.append(1)
        if len(sleeps) > 2:
            raise Stop()

    monkeypatch.setattr(c, "claim_due", flaky)
    monkeypatch.setattr(cli.time, "sleep", fake_sleep)
    with pytest.raises(Stop):
        c.run()
    assert len(calls) == 2  # the loop kept going after the failed check
    assert "auto-claim: check failed" in capsys.readouterr().out


def test_submitter_clock_falls_back_to_local_time_before_any_read():
    class C:
        grace = 20

        def now(self):
            raise ConnectionError("timeout")

    sub = cli.Submitter(C(), MemLog())
    assert abs(sub._block_time() - time.time()) < 2


# == field report (RTX 3050 Laptop at 83 C): throttle smoothly instead of stopping and starting ========
def test_thermal_step_holds_the_gpu_under_the_limit():
    d = 1.0
    for _ in range(3):
        d = cli.thermal_step(d, 83, 83)
    assert abs(d - 0.85 ** 3) < 1e-9
    for _ in range(100):
        d = cli.thermal_step(d, 90, 83)
    assert d == 0.3  # never below the floor: a hot laptop still mines
    assert cli.thermal_step(0.5, 81, 83) == 0.5  # inside the band: hold
    d = 0.5
    for _ in range(20):
        d = cli.thermal_step(d, 75, 83)
    assert d == 1.0  # cooled down: back to full speed


def test_hot_gpu_keeps_mining_throttled_without_full_pauses(worker_env, monkeypatch, capsys):
    from proofminer.telemetry import Reading

    class Hot:
        def __init__(self, *a, **k):
            pass

        def read(self):
            return Reading(temperature_c=84)  # over the 83 C limit, under the 88 C hard stop

    monkeypatch.setattr(cli, "Telemetry", Hot)
    stop = threading.Event()
    w = cli.DeviceWorker(0, worker_env.dev, _args(max_temp=83), worker_env.chain, FakeWatcher(), FakeSub(), [ALICE], stop,
                         plog=MemLog(), engine_factory=FakeEngine)
    w.start()
    assert wait_for(lambda: w.sub.q.qsize() >= 3)  # it keeps finding solutions while hot
    stop.set()
    w.join(5)
    out = capsys.readouterr().out
    assert w.thermal_duty < 1.0 and "mining at" in out and "pausing until" not in out
    assert out.count("mining at") == 1  # logged at most once a minute, not every batch


def test_packaged_app_passes_max_temp_and_duty_from_config():
    import inspect
    from proofminer import app
    src = inspect.getsource(app.main)
    assert '"--max-temp"' in src and 'cfg.get("maxTemp", 83)' in src
    assert '"--duty"' in src and 'cfg.get("duty", 1.0)' in src


def test_dashboard_lines_name_the_page_and_the_wallet_to_connect():
    lines = cli.dashboard_lines(SimpleNamespace(dashboard="https://site.example/", beneficiary=f"{ALICE}"))
    assert lines[0] == f"dashboard: https://site.example/#/miner/{ALICE}"
    assert f"connect your payout wallet {ALICE}" in lines[1] and "refill gas" in lines[1]
    assert cli.dashboard_lines(SimpleNamespace(dashboard="", beneficiary=ALICE)) == []
    assert cli.dashboard_lines(None) == []


def test_packaged_app_shows_the_dashboard_and_passes_it_to_the_miner():
    import inspect
    from proofminer import app
    src = inspect.getsource(app.main)
    assert '"--dashboard", LAUNCH["site"]' in src and "Your dashboard" in src and "Connect wallet" in src

