"""API and indexer against a local node behind a JSON-RPC proxy that behaves like public BSC endpoints:
batch-size limits, rate limits, outages and error messages that contain the endpoint URL (audit 2026-12-09:
B-1, B-2, B-3, B-8, W-11, W-14). The chain holds 200 unclaimed mining epochs and 600+ open orders."""
from __future__ import annotations

import http.client
import json
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from eth_account import Account
from web3 import Web3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import deploy_system  # noqa: E402
from indexer import indexer as ix  # noqa: E402
from indexer.api import Api, make_handler  # noqa: E402
from indexer.assistant import answer  # noqa: E402

DEPLOYER = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
ALICE = "0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a"
BOB = "0x7c852118294e51e653712a81e05800f419141751be58f605c371e15141b007a6"
EPOCHS = 200
ORDERS = 600
SECRET_URL = "https://user:hunter2@rpc.example-provider.io/v1/KEY-5f3a9c"


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class RpcProxy:
    """Forwards JSON-RPC to `upstream`, with switchable failure modes."""

    def __init__(self, upstream: str):
        self.upstream = upstream
        self.down = False             # every request fails with HTTP 503
        self.batch_limit = None       # batches longer than this are rejected (-32005 "batch length ...")
        self.rate_limit_every = 0     # every n-th batch is rejected (-32005 "limit exceeded")
        self.fail_text = None         # request bodies containing this fail with HTTP 502
        self.error_message = None     # every request answers a JSON-RPC error with this message
        self.batch_sizes, self.rejected, self.n_batches = [], 0, 0
        self.lock = threading.Lock()
        proxy = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, status, body: bytes):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                req = json.loads(body)
                if proxy.down:
                    return self._reply(503, b"upstream unavailable")
                if proxy.fail_text and proxy.fail_text in body.decode().lower():
                    return self._reply(502, b"bad gateway")
                if proxy.error_message:
                    rid = req[0]["id"] if isinstance(req, list) else req["id"]
                    return self._reply(200, json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": proxy.error_message}}).encode())
                if isinstance(req, list):
                    with proxy.lock:
                        proxy.batch_sizes.append(len(req))
                        proxy.n_batches += 1
                        n = proxy.n_batches
                    err = None
                    if proxy.batch_limit and len(req) > proxy.batch_limit:
                        err = {"code": -32005, "message": f"batch length {len(req)} exceeds limit {proxy.batch_limit}"}
                    elif proxy.rate_limit_every and n % proxy.rate_limit_every == 0:
                        err = {"code": -32005, "message": "limit exceeded"}
                    if err:
                        with proxy.lock:
                            proxy.rejected += 1
                        return self._reply(200, json.dumps({"jsonrpc": "2.0", "id": None, "error": err}).encode())
                up = urllib.request.Request(proxy.upstream, body, {"Content-Type": "application/json"})
                self._reply(200, urllib.request.urlopen(up, timeout=60).read())

        self.port = _port()
        self.srv = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.port}"

    def reset(self):
        self.down, self.batch_limit, self.rate_limit_every, self.fail_text, self.error_message = False, None, 0, None, None
        self.batch_sizes, self.rejected, self.n_batches = [], 0, 0


def _raw_sender(w3, acct, sent):
    """Sends signed transactions back to back (anvil automines each one) without waiting on receipts;
    every hash goes to `sent` so the fixture can check them all at the end."""
    state = {"nonce": w3.eth.get_transaction_count(acct.address)}
    price, chain_id = w3.eth.gas_price, w3.eth.chain_id

    def send(fn, gas=3_000_000):
        tx = fn.build_transaction({"from": acct.address, "nonce": state["nonce"], "gas": gas, "gasPrice": price, "chainId": chain_id})
        state["nonce"] += 1
        h = w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction)
        sent.append((fn.fn_name, h))
        return h
    return send


@pytest.fixture(scope="module")
def chain(tmp_path_factory):
    if not shutil.which("anvil"):
        pytest.skip("anvil required")
    port = _port()
    anvil = subprocess.Popen(["anvil", "--port", str(port), "--silent"])
    rpc = f"http://127.0.0.1:{port}"
    w3 = Web3(Web3.HTTPProvider(rpc, request_kwargs={"timeout": 60}))
    for _ in range(100):
        if w3.is_connected():
            break
        time.sleep(0.1)
    dep, alice, bob = Account.from_key(DEPLOYER), Account.from_key(ALICE), Account.from_key(BOB)
    sysrec = deploy_system.deploy_system(w3, dep, "ci-lots", dep.address)
    abi = lambda n: json.loads((ROOT / f"miner/proofminer/abi/{n}.json").read_text())
    m = w3.eth.contract(sysrec["ProofMining"], abi=abi("ProofMining"))
    lots = w3.eth.contract(sysrec["MiningLots"], abi=abi("MiningLots"))
    market = w3.eth.contract(sysrec["ProofMarket"], abi=abi("ProofMarket"))
    lotm = w3.eth.contract(sysrec["LotMarket"], abi=abi("LotMarket"))
    usdt = w3.eth.contract(sysrec["quotes"]["USDT"], abi=deploy_system.artifact("MockERC20")["abi"])
    sent = []
    d, a, b = _raw_sender(w3, dep, sent), _raw_sender(w3, alice, sent), _raw_sender(w3, bob, sent)
    now = lambda: w3.eth.get_block("latest")["timestamp"]

    d(m.functions.openEpoch())
    g, L, grace = m.functions.genesis().call(), m.functions.epochLength().call(), m.functions.submissionGrace().call()
    d(usdt.functions.mint(dep.address, 10**30))
    d(usdt.functions.approve(market.address, 2**256 - 1))
    d(usdt.functions.approve(lotm.address, 2**256 - 1))
    soon = now() + 3600  # long before the 200 epochs below are over
    for k in range(ORDERS):  # 600 live buy orders at distinct prices, then 5 that expire
        d(market.functions.placeBuy(usdt.address, 10**18 + k, 10**16, 0))
    for k in range(5):
        d(market.functions.placeBuy(usdt.address, 2 * 10**18 + k, 10**16, soon))
    expiring_bid = soon
    d(lotm.functions.placeBid(usdt.address, 10**17, 1, expiring_bid))           # first bid: expires
    d(lotm.functions.placeBid(usdt.address, 2 * 10**17, 1, 0))                   # second bid: live
    # alice mines one proof in each of 200 epochs and never claims; bob mines epoch 0 and claims it
    b(m.functions.submit(0, bob.address, 0, 10_000, 1))
    for e in range(EPOCHS):
        if e:
            w3.provider.make_request("evm_setNextBlockTimestamp", [g + e * L + 1])
        a(m.functions.submit(e, alice.address, 0, e + 1, 1))
    b(m.functions.claim(0, bob.address))
    b(lots.functions.issueLots(3))                                               # lots 1..3
    b(lots.functions.setApprovalForAll(lotm.address, True))
    b(lotm.functions.list(1, usdt.address, 10**18, 0))
    b(lotm.functions.list(2, usdt.address, 10**18, now() + 600))                 # expires
    b(lotm.functions.list(3, usdt.address, 10**18, 0))
    d(lots.functions.setApprovalForAll(lotm.address, True))
    # deployer buys lot 1 and relists it in the same block
    w3.provider.make_request("evm_setAutomine", [False])
    d(lotm.functions.buyListing(1, 2 * 10**18, 2**40))  # price plus the taker fee
    d(lotm.functions.list(1, usdt.address, 3 * 10**18, 0))
    w3.provider.make_request("evm_mine", [])
    w3.provider.make_request("evm_setAutomine", [True])
    w3.provider.make_request("evm_setNextBlockTimestamp", [max(now() + 1200, g + EPOCHS * L + grace + 10)])
    w3.provider.make_request("anvil_mine", [80])
    last = w3.eth.get_block("latest")
    failed = [(name, h.hex()) for name, h in sent if w3.eth.get_transaction_receipt(h)["status"] != 1]
    assert not failed, f"{len(failed)} setup transactions reverted: {failed[:5]}"
    relist = [ev for ev in lotm.events.Listed().get_logs(from_block=0) if ev.args.lotId == 1]
    sold = [ev for ev in lotm.events.LotSold().get_logs(from_block=0) if ev.args.lotId == 1]

    db = str(tmp_path_factory.mktemp("scale") / "index.db")
    idx = ix.Indexer(rpc, sysrec, db, [], step=2000, confirmations=0)
    while idx.sync_once():
        pass
    assert idx.last() >= last["number"] - 80
    proxy = RpcProxy(rpc)
    api = Api(proxy.url, sysrec, db)
    http_port = _port()
    srv = ThreadingHTTPServer(("127.0.0.1", http_port), make_handler(api, answer))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield {"w3": w3, "rpc": rpc, "sysrec": sysrec, "m": m, "market": market, "lotm": lotm, "usdt": usdt, "db": db,
           "proxy": proxy, "api": api, "base": f"http://127.0.0.1:{http_port}", "alice": alice.address, "bob": bob.address,
           "dep": dep, "relist": relist, "sold": sold}
    srv.shutdown()
    proxy.srv.shutdown()
    anvil.terminate()


def _get(env, path):
    try:
        r = urllib.request.urlopen(env["base"] + path, timeout=120)
        return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


# -- B-1 --------------------------------------------------------------------------------------------------
def test_batches_are_chunked_and_retried_under_endpoint_limits(chain):
    p, api, alice = chain["proxy"], chain["api"], chain["alice"]
    p.reset()
    p.batch_limit, p.rate_limit_every = 25, 4  # rejects anything over 25 calls, and every 4th batch
    f = api.mining.functions
    got = api.batch([f.workOf(e, alice) for e in range(EPOCHS)])
    assert got == [1] * EPOCHS
    assert p.rejected > 0 and max(p.batch_sizes) <= 20  # rate-limited chunks were retried, none was too long

    st, body = _get(chain, f"/api/claimable/{alice}")
    assert st == 200, body
    cl = json.loads(body)["claimable"]
    m = chain["m"].functions
    assert [c["epoch"] for c in cl] == list(range(EPOCHS))
    assert all(int(c["estimated"]) == m.pendingReward(c["epoch"], alice).call() > 0 for c in cl[:5] + cl[-5:])

    st, body = _get(chain, f"/api/miners/{alice}")
    assert st == 200, body
    d = json.loads(body)
    owed = sum(m.pendingReward(e, alice).call() for e in range(EPOCHS))
    assert int(d["stats"]["unclaimed"]) + int(d["stats"]["inProgress"]) == owed
    assert max(p.batch_sizes) <= 20


def test_claimed_epochs_are_not_queried(chain):
    """bob claimed epoch 0 (indexed): his claimable list needs no pendingReward calls at all."""
    api, bob = chain["api"], chain["bob"]
    calls = []
    real = api.batch
    api.batch = lambda c, **kw: calls.append(len(c)) or real(c, **kw)
    try:
        assert api._claimable(Web3.to_checksum_address(bob))["claimable"] == []
    finally:
        api.batch = real
    assert calls == [0]


# -- B-2 --------------------------------------------------------------------------------------------------
def test_order_book_reads_every_order_and_drops_expired(chain):
    chain["proxy"].reset()
    mv = chain["api"].market_view()
    count = chain["market"].functions.activeOrderCount().call()
    assert count == ORDERS + 5 and mv["ordersTotal"] == count and mv["ordersTruncated"] is False
    ids = [o["id"] for o in mv["orders"]]
    assert len(ids) == ORDERS == len(set(ids))  # all 600 live orders, the 5 expired ones dropped
    assert all(o["expiry"] == 0 for o in mv["orders"])
    assert {o["amount"] for o in mv["orders"]} == {str(10**16)}
    # lot listings: lot 1 was sold and relisted in one block (kept), lot 2 expired, lot 3 live
    (sale,), relist = chain["sold"], chain["relist"][-1]
    assert sale.blockNumber == relist.blockNumber and sale.logIndex < relist.logIndex
    listed = {int(l["lotId"]): l for l in mv["listings"]}
    assert sorted(listed) == [1, 3]
    assert listed[1]["seller"] == chain["dep"].address and int(listed[1]["price"]) == 3 * 10**18
    assert [(int(b["price"]), int(b["expiry"])) for b in mv["bids"]] == [(2 * 10**17, 0)]  # the expiring bid is gone


# -- B-8 --------------------------------------------------------------------------------------------------
def test_errors_never_echo_exception_text_or_rpc_urls(chain):
    p = chain["proxy"]
    p.reset()
    st, body = _get(chain, "/api/lots/-1")
    assert st == 400 and json.loads(body) == {"error": "bad request"}
    st, body = _get(chain, "/api/miners/0xZZZ")
    assert st == 400 and json.loads(body) == {"error": "bad request"}
    st, body = _get(chain, "/api/lots/99999")
    assert st == 404 and json.loads(body) == {"error": "not found"}
    p.error_message = f"upstream failure at {SECRET_URL}"
    try:
        for path in (f"/api/miners/{chain['dep'].address}", "/api/profitability?hashrate_mhs=40", "/api/market", "/api/lots/2"):
            st, body = _get(chain, path)
            text = body.decode()
            assert st == 500, (path, text)
            out = json.loads(text)
            assert out["error"] == "internal error" and len(out["id"]) == 8 and set(out) == {"error", "id"}
            assert "example-provider" not in text and "hunter2" not in text and p.url not in text and "127.0.0.1" not in text
        p.error_message = None
        p.down = True  # requests' HTTPError messages carry the URL
        st, body = _get(chain, "/api/lots/3")
        assert st == 500 and p.url not in body.decode() and str(p.port) not in body.decode()
    finally:
        p.reset()


# -- W-11 -------------------------------------------------------------------------------------------------
def test_startup_fails_closed_on_network_errors_but_accepts_missing_getters(chain, monkeypatch):
    monkeypatch.setattr(Api, "OPTIONAL_RETRY_DELAY", 0.01)
    broken = RpcProxy(chain["rpc"])
    broken.fail_text = Web3.keccak(text="feeBps()")[:4].hex().removeprefix("0x")  # selector of feeBps()
    try:
        with pytest.raises(RuntimeError, match=r"feeBps\(\) failed"):
            Api(broken.url, chain["sysrec"], chain["db"])
    finally:
        broken.srv.shutdown()
    api = chain["api"]
    assert api.cfg["miningFeeBps"] == 200 and api.cfg["tiers"]  # read normally
    # a contract without the getter (an older deployment): the call reverts, so the feature is absent
    w3 = api.w3
    no_fee = w3.eth.contract(chain["sysrec"]["ProofToken"], abi=api._abi["ProofMining"])
    assert api._optional("ProofMining", "feeBps", lambda: no_fee.functions.feeBps().call()) is None
    assert api._optional("ProofMining", "notInTheAbi", lambda: 1 / 0) is None


# -- W-14 -------------------------------------------------------------------------------------------------
def test_network_hashrate_excludes_the_epoch_in_progress(chain, tmp_path):
    api = chain["api"]
    net = api.network()
    cur = net["currentEpoch"]
    with api.db() as db:
        stats = api.epoch_stats(db)
    done = [e for e in sorted(stats) if e < cur][-24:]
    expected = sum(stats[e]["hashrate_est"] for e in done if stats[e]["work"]) / len([e for e in done if stats[e]["work"]])
    assert net["hashrateEstimate24"] == pytest.approx(expected)
    # a huge amount of work in the current, unfinished epoch does not move the estimate
    copy = tmp_path / "copy.db"
    src = sqlite3.connect(chain["db"])
    dst = sqlite3.connect(copy)
    src.backup(dst)
    src.close()
    args = {"proofId": 10**6, "epoch": cur, "beneficiary": chain["bob"], "submitter": chain["bob"], "nonce": 1,
            "difficulty": str(10**30), "tipBps": 0, "hit": "1"}
    with dst:
        dst.execute("INSERT INTO events (contract, name, block, log_index, tx, ts, args, epoch, addr, addr2, item) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    ("mining", "ProofInscribed", 10**9, 0, "0x" + "00" * 32, net["chainTime"], json.dumps(args), *ix.derived(args)))
    dst.close()
    other = Api(chain["proxy"].url, chain["sysrec"], str(copy))
    assert other.network()["hashrateEstimate24"] == pytest.approx(expected)


# -- B-3 --------------------------------------------------------------------------------------------------
def test_indexer_survives_an_rpc_outage_and_resumes(chain, tmp_path, monkeypatch):
    monkeypatch.setattr(ix, "MIN_BACKOFF", 0.05)
    monkeypatch.setattr(ix, "MAX_BACKOFF", 0.2)
    p = RpcProxy(chain["rpc"])
    idx = ix.Indexer(p.url, chain["sysrec"], str(tmp_path / "outage.db"), [], step=5000, confirmations=0)
    p.down = True  # every call fails, including the very first finalized-block read
    stop = threading.Event()
    t = threading.Thread(target=idx.run, args=(0.05, stop), daemon=True)
    t.start()
    started = time.monotonic()
    try:
        failures = []
        for _ in range(200):  # each failed call takes ~2 s (web3 retries HTTP errors itself)
            if idx.last_error is not None and idx.last_error not in failures:
                failures.append(idx.last_error)
            if len(failures) >= 1 and time.monotonic() - started > 6:
                break
            time.sleep(0.05)
        assert t.is_alive() and failures and idx.last() == int(chain["sysrec"]["block"]) - 1
        p.down = False
        target = chain["w3"].eth.get_block("finalized")["number"]
        for _ in range(300):
            if idx.indexed_to >= target:
                break
            time.sleep(0.1)
        assert idx.indexed_to >= target and idx.last_error is None and t.is_alive()
        with sqlite3.connect(tmp_path / "outage.db") as db:
            assert db.execute("SELECT COUNT(*) FROM events WHERE name='ProofInscribed'").fetchone()[0] == EPOCHS + 1
    finally:
        stop.set()
        t.join(5)
        p.srv.shutdown()
