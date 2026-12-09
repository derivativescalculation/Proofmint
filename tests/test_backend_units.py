"""Backend hardening without a chain (audit 2026-12-09): indexed SQL paths and their speed (B-4), schema migration,
incremental epoch statistics, indexer head safety (B-9/B-10), the watchdog (B-3), the profitability estimate
(W-1, B-14), the assist rate limiter (B-5) and the assistant's facts and secret handling (W-6/M-9/B-17)."""
from __future__ import annotations

import json
import random
import sqlite3
import sys
import threading
import time
import tracemalloc
from collections import OrderedDict
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from indexer import analytics, assistant  # noqa: E402
from indexer import indexer as ix  # noqa: E402
from indexer.api import Api, BadRequest, RateLimiter, clamp_limit, is_rate_limited, parse_addr, parse_int  # noqa: E402
from indexer.serve import watchdog  # noqa: E402

L = 3600
MINERS = [f"0x{i:040x}" for i in range(1, 41)]



def _proof_rows(n, start_block=1000, seed=7):
    rnd = random.Random(seed)
    rows = []
    for k in range(n):
        epoch = k // 400
        m = MINERS[rnd.randrange(len(MINERS))]
        args = {"proofId": k + 1, "epoch": epoch, "beneficiary": m, "submitter": MINERS[(k * 7) % len(MINERS)],
                "nonce": k, "difficulty": str(2**40 + rnd.randrange(2**30)), "tipBps": 0, "hit": "12345"}
        rows.append(("mining", "ProofInscribed", start_block + k // 3, k % 3, f"0x{k:064x}", 1_700_000_000 + k, json.dumps(args)))
    for e in range(n // 400 + 1):
        args = {"epoch": e, "challenge": "0x" + "00" * 32, "minDifficulty": 2**28, "entropy": "0x" + "00" * 32,
                "parentBlockHash": "0x" + "00" * 32, "hashrate": 0, "reward": str(500 * 10**18)}
        rows.append(("mining", "EpochOpened", start_block + e * 1000, 99, f"0x{e:064x}", 1_700_000_000, json.dumps(args)))
    return rows


def _make_db(path, rows, old_schema=False):
    db = sqlite3.connect(path)
    if old_schema:  # the schema before derived columns existed
        db.executescript("""CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE events (contract TEXT, name TEXT, block INTEGER, log_index INTEGER, tx TEXT, ts INTEGER, args TEXT,
            PRIMARY KEY (block, log_index)); CREATE INDEX ev_name ON events(contract, name);""")
        with db:
            db.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?)", rows)
    else:
        ix.init_db(db)
        with db:
            db.executemany("INSERT INTO events (contract, name, block, log_index, tx, ts, args, epoch, addr, addr2, item) "
                           "VALUES (?,?,?,?,?,?,?,?,?,?,?)", [(*r, *ix.derived(json.loads(r[6]))) for r in rows])
    db.close()


def _bare_api(path) -> Api:
    """An Api over a database only (no RPC): enough for the SQL read paths."""
    api = object.__new__(Api)
    api.db_path = str(path)
    api._cache, api.lock = OrderedDict(), threading.Lock()
    api.stats = analytics.EpochStats(L)
    api.cfg = {"epochLength": L}
    return api


def _old_proofs(path, limit, miner=None, epoch=None):
    """The pre-audit implementation, kept here as the reference for identical results."""
    with sqlite3.connect(path) as db:
        ps = list(analytics.rows(db, "mining", "ProofInscribed"))
    if miner:
        ps = [p for p in ps if p["beneficiary"].lower() == miner.lower()]
    if epoch is not None:
        ps = [p for p in ps if p["epoch"] == epoch]
    return ps[::-1][:limit]


# -- B-4: indexed SQL, identical results, speed ---------------------------------------------------------
def test_proofs_sql_matches_previous_implementation(tmp_path):
    path = tmp_path / "small.db"
    _make_db(path, _proof_rows(3000))
    api = _bare_api(path)
    assert api.proofs(8) == _old_proofs(path, 8)
    assert api.proofs(200) == _old_proofs(path, 200)
    m = MINERS[3]
    assert api.proofs(50, miner=m) == _old_proofs(path, 50, miner=m)
    assert api.proofs(50, miner=m.upper().replace("0X", "0x")) == _old_proofs(path, 50, miner=m)
    assert api.proofs(10_000, epoch=2) == _old_proofs(path, 10_000, epoch=2)
    with pytest.raises(BadRequest):
        api.proofs(8, miner="0xZZZ")
    # incremental epoch statistics equal a full recomputation, including after more events arrive
    with api.db() as db:
        assert api.stats.get(db) == _plain(analytics.epoch_stats(db, L))
    more = _proof_rows(3600)[3000:3600]
    db = sqlite3.connect(path)
    with db:
        db.executemany("INSERT INTO events (contract, name, block, log_index, tx, ts, args, epoch, addr, addr2, item) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?)", [(*r, *ix.derived(json.loads(r[6]))) for r in more if r[1] == "ProofInscribed"])
    db.close()
    with api.db() as db:
        assert api.stats.get(db) == _plain(analytics.epoch_stats(db, L))


def _plain(stats):
    return {e: {**v, "miners": dict(v["miners"])} for e, v in stats.items()}


def test_latest_proofs_stay_fast_on_a_large_table(tmp_path):
    """150k ProofInscribed rows: proofs(limit=8) reads 8 rows through the index, not the table."""
    path = tmp_path / "big.db"
    _make_db(path, _proof_rows(150_000))
    api = _bare_api(path)
    api.proofs(8)  # warm the OS file cache
    tracemalloc.start()
    t0 = time.perf_counter()
    for _ in range(5):
        got = api.proofs(8)
    elapsed = (time.perf_counter() - t0) / 5
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert len(got) == 8 and got[0]["proofId"] == 150_000
    assert elapsed < 0.2, f"proofs(limit=8) took {elapsed:.3f}s"
    assert peak < 2 * 1024 * 1024, f"proofs(limit=8) peaked at {peak} bytes"
    t0 = time.perf_counter()
    mine = api.proofs(50, miner=MINERS[5])
    assert time.perf_counter() - t0 < 0.2 and len(mine) == 50 and all(p["beneficiary"] == MINERS[5] for p in mine)
    with api.db() as db:
        plan = " ".join(str(r) for r in db.execute(
            "EXPLAIN QUERY PLAN SELECT block, log_index, tx, ts, args FROM events WHERE contract='mining' "
            "AND name='ProofInscribed' ORDER BY block DESC, log_index DESC LIMIT 8"))
    assert "ev_pos" in plan and "TEMP B-TREE" not in plan, plan


def test_migration_backfills_old_databases(tmp_path):
    path = tmp_path / "old.db"
    rows = _proof_rows(1200)
    lot_rows = [("lots", "Transfer", 9_000_000, 0, "0x" + "ab" * 32, 1, json.dumps({"from": "0x" + "00" * 20, "to": MINERS[0], "tokenId": 7})),
                ("lotmarket", "BidFilled", 9_000_001, 0, "0x" + "cd" * 32, 1, json.dumps({"bidId": 3, "lotId": 7, "seller": MINERS[1], "price": "1", "fee": "0"}))]
    _make_db(path, rows + lot_rows, old_schema=True)
    db = ix.connect(str(path))
    ix.init_db(db)
    assert ix.schema_version(db) == ix.SCHEMA_VERSION
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    missing = db.execute("SELECT COUNT(*) FROM events WHERE name='ProofInscribed' AND (epoch IS NULL OR addr IS NULL OR addr2 IS NULL)").fetchone()[0]
    assert missing == 0
    assert db.execute("SELECT addr, addr2, item FROM events WHERE contract='lots'").fetchone() == (MINERS[0], "0x" + "00" * 20, 7)
    assert db.execute("SELECT addr, item FROM events WHERE contract='lotmarket'").fetchone() == (MINERS[1], 3)  # a bid fill is keyed by bid
    ix.init_db(db)  # idempotent
    db.close()
    api = _bare_api(path)
    assert api.proofs(30, miner=MINERS[2]) == _old_proofs(path, 30, miner=MINERS[2])


# -- B-6 / B-8 input parsing ----------------------------------------------------------------------------
def test_limits_and_parsers():
    assert clamp_limit(None) == 50 and clamp_limit("0") == 1 and clamp_limit("-5") == 1
    assert clamp_limit("100000000000") == 200 and clamp_limit("17") == 17
    for bad in ("abc", "1.5", "1e3", "0x10"):
        with pytest.raises(BadRequest):
            clamp_limit(bad)
    with pytest.raises(BadRequest):
        parse_int("-1")
    with pytest.raises(BadRequest):
        parse_addr("0xZZZ")
    assert parse_addr(MINERS[0]) == "0x0000000000000000000000000000000000000001"
    assert is_rate_limited(RuntimeError("{'code': -32005, 'message': 'limit exceeded'}"))
    assert is_rate_limited(RuntimeError("batch length exceeds 100"))
    assert not is_rate_limited(RuntimeError("execution reverted"))


# -- B-9 / B-10 indexer head ----------------------------------------------------------------------------
class _Eth:
    def __init__(self, head, finalized=None, fail=False):
        self.block_number_value, self.finalized, self.fail = head, finalized, fail

    @property
    def block_number(self):
        if self.fail:
            raise ConnectionError("down")
        return self.block_number_value

    def get_block(self, tag):
        if self.fail or self.finalized is None:
            raise ValueError("finalized tag not supported")
        return {"number": self.finalized}


class _W3:
    def __init__(self, **kw):
        self.eth = _Eth(**kw)


def _offline_indexer(tmp_path, confirmations=0):
    system = {"ProofMining": "0x" + "11" * 20, "ProofToken": "0x" + "22" * 20, "block": 100}
    return ix.Indexer("http://127.0.0.1:9", system, str(tmp_path / "i.db"), [], step=10, confirmations=confirmations)


def test_safe_head_skips_without_finalized_and_clamps_to_logs_head(tmp_path):
    idx = _offline_indexer(tmp_path)
    idx.w3 = _W3(head=500, finalized=None)
    with pytest.raises(ix.SkipPass):
        idx.safe_head()  # never falls back to head with 0 confirmations
    (tmp_path / "c").mkdir()
    idx2 = _offline_indexer(tmp_path / "c", confirmations=5)
    idx2.w3 = _W3(head=500, finalized=None)
    assert idx2.safe_head() == 495  # with confirmations configured, head minus confirmations is still safe
    # the logs endpoints lag the finalized block: only blocks they have are requested, from endpoints that have them
    idx.w3 = _W3(head=500, finalized=480)
    idx.log_w3s = [_W3(head=300), _W3(head=150), _W3(head=0, fail=True)]
    seen = []
    idx.contracts = {"mining": ([_Contract(seen, 0), _Contract(seen, 1), _Contract(seen, 2)], ["ProofInscribed"])}
    idx.sync_once()
    assert idx.last() == 299  # start 100, bounded batch of 20 * step
    assert seen and all(i == 0 for i, _, _ in seen) and max(hi for _, _, hi in seen) <= 299
    idx.step = 1000
    idx.sync_once()
    assert idx.last() == 300 and all(i == 0 for i, _, _ in seen)  # clamped to the logs endpoint's own head


class _Contract:
    def __init__(self, seen, i):
        self.events = type("E", (), {"ProofInscribed": _Event(seen, i)})()


class _Event:
    def __init__(self, seen, i):
        self.seen, self.i = seen, i

    def get_logs(self, from_block, to_block):
        self.seen.append((self.i, from_block, to_block))
        return []


def test_indexer_loop_survives_errors_and_backs_off(tmp_path, monkeypatch):
    idx = _offline_indexer(tmp_path)
    monkeypatch.setattr(ix, "MIN_BACKOFF", 0.01)
    monkeypatch.setattr(ix, "MAX_BACKOFF", 0.04)
    calls = []

    def flaky():
        calls.append(time.monotonic())
        if len(calls) < 6:
            raise ConnectionError("rpc down")
        idx.caught_up = True
        idx.indexed_to = 4242
        return 0

    idx.sync_once = flaky
    stop = threading.Event()
    t = threading.Thread(target=idx.run, args=(0.01, stop), daemon=True)
    t.start()
    for _ in range(200):
        if idx.indexed_to == 4242:
            break
        time.sleep(0.02)
    assert t.is_alive() and idx.indexed_to == 4242 and len(calls) >= 6
    gaps = [b - a for a, b in zip(calls, calls[1:6])]
    assert gaps[-1] >= gaps[0]  # backoff grows
    stop.set()
    t.join(2)
    assert not t.is_alive()


# -- B-3 watchdog -----------------------------------------------------------------------------------------
class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class _Idx:
    indexed_to = 100


def _run_watchdog(idx, alive=True, head=None, stale_after=600, rounds=100):
    clock, reasons = _Clock(), []
    thread = type("T", (), {"is_alive": lambda self: alive})()
    heads = iter(head) if head is not None else None

    def chain_head():
        return next(heads)

    def stop_after():
        stop.set() if clock.t > rounds * 30 else None

    stop = threading.Event()

    def sleep(s):
        clock.sleep(s)
        stop_after()

    watchdog(idx, thread, chain_head, stale_after=stale_after, period=30, exit_fn=reasons.append, clock=clock, sleep=sleep, stop=stop)
    return reasons


def test_watchdog_exits_only_when_the_indexer_is_dead_or_wedged():
    assert "not running" in _run_watchdog(_Idx(), alive=False)[0]
    # index not advancing while the loop keeps running (logs RPC down or lagging): no restart, the site stays up
    moving = (1000 + i for i in range(10_000))
    assert _run_watchdog(_Idx(), head=moving) == []

    class Wedged(_Idx):
        heartbeat = -10_000.0  # the loop stopped turning long ago
    assert "has not run" in _run_watchdog(Wedged(), head=(1000 + i for i in range(10_000)))[0]
    # chain not moving (local node) or RPC unreachable: no exit
    assert _run_watchdog(_Idx(), head=(1000 for _ in range(10_000))) == []

    class Dead:
        def __iter__(self):
            return self

        def __next__(self):
            raise ConnectionError("rpc down")
    assert _run_watchdog(_Idx(), head=Dead()) == []
    # progress resets the timer
    idx = _Idx()
    heads = (1000 + i for i in range(10_000))

    def advancing():
        idx.indexed_to += 1
        return next(heads)
    assert _run_watchdog(idx, head=_Calls(advancing)) == []


class _Calls:
    def __init__(self, fn):
        self.fn = fn

    def __iter__(self):
        return self

    def __next__(self):
        return self.fn()


# -- W-1 / B-14 profitability ---------------------------------------------------------------------------
TIERS = [(4.5e9, 2000.0), (45e9, 20000.0)]


def test_profitability_without_network_data_gives_example_not_full_share():
    p = analytics.profitability(45, 0, 0, 0.01, 0, 500, 3600, 2, 1_100_000, 0.1, 600, 200, tiers=TIERS, base_reward=500)
    assert p["estimate_available"] is False and p["network_hashrate"] == 0
    assert p["proof_per_day"] is None and p["share_of_network"] is None and p["profit_usd_per_day"] is None
    ex = p["example"]
    assert ex["network_hashrate"] == 4.5e9
    assert ex["share_of_network"] == pytest.approx(45e6 / (4.5e9 + 45e6))
    assert ex["epoch_reward"] == 2000  # 4.5 GH/s + the user reaches the first tier
    assert ex["proof_per_day"] == pytest.approx(2000 * 24 * ex["share_of_network"] * 0.98)
    assert p["assumptions"] == "excludes electricity and hardware; not guaranteed"
    assert p["gas_usd_per_day"] == pytest.approx(2 * 24 * 1_100_000 * 0.1e-9 * 600)
    json.dumps(p, allow_nan=False)


def test_profitability_tier_counts_the_users_own_hashrate():
    # network 4.4 GH/s alone is below the first tier; with a 200 MH/s rig it reaches it
    p = analytics.profitability(200, 0, 0, 0, 4.4e9, 500, 3600, 2, 1_100_000, 0.1, 600, 200, tiers=TIERS, base_reward=500)
    assert p["estimate_available"] is True and p["epoch_reward"] == 2000
    share = 200e6 / (4.4e9 + 200e6)
    assert p["share_of_network"] == pytest.approx(share)
    assert p["proof_per_day"] == pytest.approx(2000 * 24 * share * 0.98)
    small = analytics.profitability(1, 0, 0, 0, 4.4e9, 500, 3600, 2, 1_100_000, 0.1, 600, 200, tiers=TIERS, base_reward=500)
    assert small["epoch_reward"] == 500
    assert small["example"] is None and small["break_even_proof_usd"] > 0
    no_tiers = analytics.profitability(47, 100, 0.1, 1, 1e9, 50, 60, 2, 1_100_000, 1, 450, 200)
    assert no_tiers["epoch_reward"] == 50 and no_tiers["assumptions"] == "excludes hardware; not guaranteed"


# -- B-5 rate limiter -----------------------------------------------------------------------------------
def test_rate_limiter_per_client_and_daily_cap():
    rl = RateLimiter(per_minute=10, per_day=25)
    t = 1_000_000.0
    assert all(rl.allow("a", t + i) for i in range(10))
    assert not rl.allow("a", t + 11)
    assert rl.allow("b", t + 11)
    assert rl.allow("a", t + 61)  # the window slides
    for i in range(30):
        rl.allow(f"c{i}", t + 100 + i)
    assert not rl.allow("fresh", t + 200)  # global daily cap reached
    assert rl.allow("fresh", t + 86_400 * 2)  # next day


# -- W-6 / M-9 / B-17 assistant -------------------------------------------------------------------------
PHRASE = "legal winner thank year wave sausage worth useful legal winner thank yellow"  # BIP-39 test vector


def test_assistant_refuses_secrets_before_any_model_call(monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("a secret reached the model call")

    monkeypatch.setattr(assistant, "claude_answer", boom)
    for q in (f"my key is 0x{'ab' * 32} why does it fail", f"is this ok: {PHRASE}", f"seed {PHRASE.upper()}",
              "4c0883a69102937d6231471b5dbb6204fe5129617082792ae468d01a3f362318"):
        out = assistant.answer({"question": q})
        assert out["answer"].startswith("Never type a seed phrase or private key anywhere: not into the miner, this site or this assistant.")
        assert out.get("secretDetected") is True and "ab" * 32 not in out["answer"] and "sausage" not in out["answer"]


def test_assistant_scrubs_telemetry_values_and_keys():
    t = assistant.sanitize({"note": f"key 0x{'cd' * 32}", "words": PHRASE, "gpu": "GTX 1660", "privateKey": "x",
                            "nested": [{"seed_phrase": "y", "ok": 1, "v": "1" * 64}]})
    dumped = json.dumps(t)
    assert "cd" * 32 not in dumped and "sausage" not in dumped and "1" * 64 not in dumped
    assert t["gpu"] == "GTX 1660" and "privateKey" not in t and t["nested"] == [{"ok": 1, "v": "[redacted]"}]


def test_assistant_ordinary_questions_are_not_mistaken_for_secrets(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    for q in ("please help with mining setup since windows keeps closing the miner window after start every single time today",
              "what does the error mean when the miner says invalid nonce again"):
        assert not assistant.contains_secret(q), q


def test_assistant_rules_are_current_and_safe(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    ans = lambda q, t=None: assistant.answer({"question": q, "telemetry": t or {}})["answer"]
    mem = ans("my miner says MEM_OBJECT_ALLOCATION_FAILURE")
    assert "ProofMint-Miner.exe preflight" in mem and "python -m proofminer preflight" in mem
    assert "preflight" in ans("clEnqueueNDRangeKernel returned -4")
    assert "preflight" in ans("status", {"code": -4})
    for q in ("GPU at -40 C on my test bench", "started 2026-4 and the hashrate is fine", "the miner window is v1-4x"):
        assert "could not be allocated" not in ans(q), q
    lots = ans("how do I withdraw or redeem my lots?")
    assert "Use the Portfolio page: connect your payout wallet and use Withdraw, Issue or Redeem." in lots
    assert "Never put your payout wallet's private key into the miner." in lots
    assert "proofminer lots" not in lots and "PROOFMINT_ACCOUNT_KEY" not in lots
    assert "about 2 proofs per epoch" in ans("how much gas does it use")
    assert "not an exchange" in ans("can I use my exchange deposit address as payout address?")
    f = assistant.FACTS
    for fact in ("1 hour", "10 minutes", "500, 2,000 or 20,000", "4.5 GH/s", "45 GH/s", "no halving", "21,000,000", "2% mining fee",
                 "10 PROOF", "difficulty once per epoch", "2 proofs per epoch", "not an exchange", "little BNB",
                 "created locally", "ProofMint-Miner.exe", "python -m proofminer"):
        assert fact in f, fact
    assert "4 proofs" not in f and "time-based" not in f
    assert assistant.MAX_TOKENS <= 1500
    assert "never sees keys" not in (assistant.__doc__ or "")
