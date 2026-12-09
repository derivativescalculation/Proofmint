"""Indexer + public API against a real local node with the full system deployed and real activity.
Every API answer is checked against the chain; every returned tx hash must exist and have succeeded."""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from eth_account import Account
from web3 import Web3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import deploy_system  # noqa: E402
from indexer.api import Api, make_handler  # noqa: E402
from indexer.assistant import answer  # noqa: E402
from indexer.indexer import Indexer  # noqa: E402

DEPLOYER = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
ALICE = "0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a"
BOB = "0x7c852118294e51e653712a81e05800f419141751be58f605c371e15141b007a6"


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _send(w3, acct, fn, gas=3_000_000):
    tx = fn.build_transaction({"from": acct.address, "nonce": w3.eth.get_transaction_count(acct.address),
                               "gas": gas, "gasPrice": w3.eth.gas_price, "chainId": w3.eth.chain_id})
    rc = w3.eth.wait_for_transaction_receipt(w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction))
    assert rc["status"] == 1
    return rc


@pytest.fixture(scope="module")
def env(tmp_path_factory, monkeypatch_module=None):
    if not shutil.which("anvil"):
        pytest.skip("anvil required")
    port = _port()
    proc = subprocess.Popen(["anvil", "--port", str(port), "--silent"])
    rpc = f"http://127.0.0.1:{port}"
    w3 = Web3(Web3.HTTPProvider(rpc))
    for _ in range(100):
        if w3.is_connected():
            break
        time.sleep(0.1)
    dep, alice, bob = Account.from_key(DEPLOYER), Account.from_key(ALICE), Account.from_key(BOB)
    sysrec = deploy_system.deploy_system(w3, dep, "ci-lots", dep.address)
    abi = lambda n: json.loads((ROOT / f"miner/proofminer/abi/{n}.json").read_text())
    m = w3.eth.contract(sysrec["ProofMining"], abi=abi("ProofMining"))
    lots = w3.eth.contract(sysrec["MiningLots"], abi=abi("MiningLots"))
    tok = w3.eth.contract(sysrec["ProofToken"], abi=abi("ProofToken"))
    market = w3.eth.contract(sysrec["ProofMarket"], abi=abi("ProofMarket"))
    lotm = w3.eth.contract(sysrec["LotMarket"], abi=abi("LotMarket"))
    usdt = w3.eth.contract(sysrec["quotes"]["USDT"], abi=deploy_system.artifact("MockERC20")["abi"])

    _send(w3, dep, m.functions.openEpoch())
    n = 0
    for who, k in ((alice, 3), (bob, 1)):
        for _ in range(k):
            n += 1
            _send(w3, dep, m.functions.submit(0, who.address, 0, n, 1))
    w3.provider.make_request("evm_increaseTime", [90])
    w3.provider.make_request("evm_mine", [])
    for who in (alice, bob):
        _send(w3, dep, m.functions.claim(0, who.address))
    _send(w3, alice, lots.functions.issueLots(10))
    _send(w3, alice, lots.functions.withdraw(5 * 10**18, alice.address))
    # PROOF order book: alice sells 2 PROOF at 3 USDT, bob buys 1
    _send(w3, alice, tok.functions.approve(market.address, 2**256 - 1))
    _send(w3, alice, market.functions.placeSell(usdt.address, 3 * 10**18, 2 * 10**18, 0))
    _send(w3, dep, usdt.functions.mint(bob.address, 1000 * 10**18))
    _send(w3, bob, usdt.functions.approve(market.address, 2**256 - 1))
    _send(w3, bob, market.functions.buy(usdt.address, [1], [10**18], 10**20, 2**40))
    # Lot market: alice lists lot 2; bob bids for any lot
    _send(w3, alice, lots.functions.setApprovalForAll(lotm.address, True))
    _send(w3, alice, lotm.functions.list(2, usdt.address, 5 * 10**18, 0))
    _send(w3, bob, usdt.functions.approve(lotm.address, 2**256 - 1))
    _send(w3, bob, lotm.functions.placeBid(usdt.address, 4 * 10**18, 2, 0))
    w3.provider.make_request("anvil_mine", [80])  # let everything become "finalized" on anvil

    db = str(tmp_path_factory.mktemp("idx") / "index.db")
    idx = Indexer(rpc, sysrec, db, [], step=500, confirmations=0)
    while idx.sync_once():
        pass
    api = Api(rpc, sysrec, db)
    http_port = _port()
    srv = ThreadingHTTPServer(("127.0.0.1", http_port), make_handler(api, answer))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield {"w3": w3, "base": f"http://127.0.0.1:{http_port}", "m": m, "lots": lots, "tok": tok,
           "alice": alice.address, "bob": bob.address, "rpc": rpc, "sysrec": sysrec, "lotm": lotm, "db": db}
    srv.shutdown()
    proc.terminate()


def get(env, path):
    return json.load(urllib.request.urlopen(env["base"] + path, timeout=30))


def _tx_ok(w3, h):
    return w3.eth.get_transaction_receipt(h)["status"] == 1


def test_config_and_network_match_chain(env):
    cfg = get(env, "/api/config")
    assert cfg["epochLength"] == env["m"].functions.epochLength().call()
    assert cfg["lotSize"] == str(env["lots"].functions.lotSize().call())
    net = get(env, "/api/network")
    assert net["proofCount"] == 4
    assert net["totalSupply"] == str(env["tok"].functions.totalSupply().call())
    assert net["lots"]["outstanding"] == env["lots"].functions.outstanding().call() == 10  # escrowed lots stay outstanding until redeemed


def test_epochs_proofs_and_traceability(env):
    epochs = get(env, "/api/epochs")
    assert epochs[0]["epoch"] == 0 and epochs[0]["proofs"] == 4 and epochs[0]["miners"] == 2
    proofs = get(env, "/api/proofs?limit=10")
    assert len(proofs) == 4
    assert all(_tx_ok(env["w3"], p["tx"]) for p in proofs)
    assert len(get(env, f"/api/proofs?miner={env['alice']}")) == 3
    assert len(get(env, "/api/epochs/0")["proofs"]) == 4


def test_miner_lots_and_leaderboard(env):
    lb = get(env, "/api/miners")
    assert lb[0]["miner"] == env["alice"] and abs(lb[0]["share"] - 0.75) < 1e-9
    a = get(env, f"/api/miners/{env['alice']}")
    assert a["lots"]["entitlement"] == str(env["lots"].functions.progress(env["alice"]).call())
    assert a["proofBalance"] == str(env["tok"].functions.balanceOf(env["alice"]).call())
    lot = get(env, "/api/lots/1")
    assert lot["miner"] == env["alice"] and lot["owner"] == env["alice"] and not lot["redeemed"]
    assert all(_tx_ok(env["w3"], h["tx"]) for h in lot["history"])


def test_miner_dashboard_matches_chain(env):
    m, alice = env["m"].functions, env["alice"]
    d = get(env, f"/api/miners/{alice}")["stats"]
    proofs = get(env, f"/api/proofs?miner={alice}")
    # rigs are the gas wallets that really submitted alice's proofs, and their counts add up
    assert sum(r["proofs"] for r in d["rigs"]) == len(proofs) == 3
    assert {r["address"] for r in d["rigs"]} == {p["submitter"] for p in proofs}
    # unclaimed + in progress is exactly what the contract still owes alice
    owed = sum(m.pendingReward(e, alice).call() for e in {p["epoch"] for p in proofs})
    assert int(d["unclaimed"]) + int(d["inProgress"]) == owed
    claims = get(env, f"/api/miners/{alice}")["claims"]
    assert int(d["claimedTotal"]) == sum(int(c["amount"]) for c in claims)
    assert 0 <= d["share24h"] <= 1 and d["hashrate24h"] >= 0 and d["lastProof"] == max(p["ts"] for p in proofs)


def test_health_reports_indexed_contracts(env):
    h = get(env, "/api/health")
    assert h["ok"] and h["contractsMatch"] and h["contracts"]["mining"] == env["m"].address
    assert h["indexedTo"] <= h["chainHead"] and h["events"]["mining.ProofInscribed"]["count"] == 4
    # the database refuses to be reused for a different deployment
    other = dict(env["sysrec"], ProofMining="0x000000000000000000000000000000000000dEaD")
    with pytest.raises(SystemExit, match="other contracts"):
        Indexer(env["rpc"], other, env["db"], [], step=500, confirmations=0)


def test_market_view(env):
    mk = get(env, "/api/market")
    assert len(mk["trades"]) == 1 and mk["trades"][0]["taker"] == env["bob"]
    assert len(mk["orders"]) == 1 and mk["orders"][0]["remaining"] == str(10**18)
    assert [l["lotId"] for l in mk["listings"]] == [2]
    assert len(mk["bids"]) == 1 and mk["bids"][0]["remaining"] == 2


def test_analytics_endpoints(env):
    an = get(env, "/api/anomalies")
    assert "thresholds" in an and isinstance(an["alerts"], list)
    assert any(a["type"] == "work_concentration" for a in an["alerts"])  # alice did 75% of epoch 0
    pr = get(env, "/api/profitability?hashrate_mhs=47&power_w=100&kwh_usd=0.1&proof_usd=1")
    assert 0 <= pr["share_of_network"] <= 1
    assert "estimate" in pr["note"].lower() and pr["electricity_usd_per_day"] == 100 * 24 / 1000 * 0.1
    assert pr["mining_fee_bps"] == 200  # the ci-lots deployment charges 2%; PROOF/day is net of it
    assert pr["break_even_proof_usd"] == pytest.approx((pr["electricity_usd_per_day"] + pr["gas_usd_per_day"]) / pr["proof_per_day"])


def test_assistant_rule_fallback_and_secret_stripping(env, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    body = json.dumps({"question": "my miner says MEM_OBJECT_ALLOCATION_FAILURE",
                       "telemetry": {"temperature_c": 60, "private_key": "0xdeadbeef"}}).encode()
    req = urllib.request.Request(env["base"] + "/api/assist", body, {"Content-Type": "application/json"})
    out = json.load(urllib.request.urlopen(req, timeout=30))
    assert out["source"] == "rules" and "preflight" in out["answer"]
    from indexer.assistant import sanitize
    assert "private_key" not in sanitize({"private_key": "x", "nested": {"seed_phrase": "y", "ok": 1}})
    assert sanitize({"nested": {"seed_phrase": "y", "ok": 1}}) == {"nested": {"ok": 1}}


def test_marketplace_opens_a_week_after_mining_starts(env):
    cfg = get(env, "/api/config")
    assert cfg["marketOpensAt"] == cfg["genesis"] + 7 * 86400


def test_config_exposes_fees_and_quote_decimals(env):
    cfg = get(env, "/api/config")
    assert cfg["takerFeeBps"] == 50 and cfg["lotTakerFeeBps"] == 50
    assert cfg["quoteDecimals"] == {a: 18 for a in cfg["quotes"].values()}


def test_lots_owned_and_claimable(env):
    lots = env["lots"].functions
    owned = get(env, f"/api/lots?owner={env['alice'].lower()}")
    assert owned["owner"] == env["alice"]
    assert owned["lots"] == [i for i in range(1, 11) if i != 2]  # lot 2 is escrowed by the lot market
    assert all(lots.ownerOf(i).call() == env["alice"] for i in owned["lots"])
    assert lots.ownerOf(2).call() == env["lotm"].address
    assert get(env, f"/api/lots?owner={env['bob']}")["lots"] == []
    cl = get(env, f"/api/claimable/{env['bob']}")
    assert cl["account"] == env["bob"] and cl["claimable"] == []  # epoch 0 was claimed in setup
    assert env["m"].functions.claimed(0, env["bob"]).call()


def test_web_app_is_served_with_pinned_ethers(env):
    import base64
    import hashlib
    import re
    html = urllib.request.urlopen(env["base"] + "/", timeout=30).read().decode()
    assert "<title>ProofMint" in html and "#/risks" in html and 'id="wallet-root"' in html
    sri = re.search(r'src="(vendor/ethers-[^"]+)"\s+integrity="sha384-([^"]+)"', html)
    assert sri, "ethers must be loaded from the vendored copy with an integrity hash"
    vendored = urllib.request.urlopen(f"{env['base']}/{sri.group(1)}", timeout=30).read()
    assert base64.b64encode(hashlib.sha384(vendored).digest()).decode() == sri.group(2)
    for asset in ("app.js", "style.css"):
        assert urllib.request.urlopen(f"{env['base']}/{asset}", timeout=30).status == 200
    if shutil.which("node"):
        subprocess.run(["node", "--check", str(ROOT / "web/app.js")], check=True)


def test_container_entrypoint_indexes_and_serves(env, tmp_path):
    """indexer.serve (the Railway entrypoint) configured only through environment variables."""
    import os
    port = _port()
    e = dict(os.environ, PORT=str(port), PROOFMINT_RPC=env["rpc"], PROOFMINT_SYSTEM_JSON=json.dumps(env["sysrec"]),
             PROOFMINT_DB=str(tmp_path / "data" / "index.db"), PROOFMINT_STEP="500", PROOFMINT_INTERVAL="0.5")
    e.pop("ANTHROPIC_API_KEY", None)
    proc = subprocess.Popen([sys.executable, "-m", "indexer.serve"], cwd=ROOT, env=e)
    try:
        base, proofs = f"http://127.0.0.1:{port}", None
        for _ in range(120):
            try:
                proofs = json.load(urllib.request.urlopen(base + "/api/proofs", timeout=5))
                if len(proofs) == 4:
                    break
            except OSError:
                pass
            time.sleep(0.5)
        assert proofs is not None and len(proofs) == 4
        assert json.load(urllib.request.urlopen(base + "/api/config", timeout=5))["contracts"]["ProofMining"] == env["sysrec"]["ProofMining"]
        assert b"ProofMint" in urllib.request.urlopen(base + "/", timeout=5).read()
    finally:
        proc.terminate()
        proc.wait(10)


def test_static_files_gzip_cache_and_no_traversal(env):
    import gzip
    import http.client
    from urllib.parse import urlparse
    u = urlparse(env["base"])

    def raw(path, headers=None):
        c = http.client.HTTPConnection(u.hostname, u.port, timeout=30)
        c.request("GET", path, headers=headers or {})
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read()

    plain = (ROOT / "web/app.js").read_bytes()
    st, h, body = raw("/app.js", {"Accept-Encoding": "gzip"})
    assert st == 200 and h["Content-Encoding"] == "gzip" and gzip.decompress(body) == plain and h["Cache-Control"] == "no-cache"
    st, h, body = raw("/vendor/ethers-6.13.4.umd.min.js")
    assert st == 200 and "Content-Encoding" not in h and "immutable" in h["Cache-Control"]
    for evil in ("/../indexer/api.py", "/%2e%2e/indexer/api.py", "/..%2f..%2f.env", "/vendor/../../README.md"):
        st, _, body = raw(evil)
        assert st == 404 and b"import" not in body, evil


def test_concurrent_requests_with_batched_reads(env):
    """Batched RPC reads on parallel request threads must not interfere (one web3 instance per thread)."""
    from concurrent.futures import ThreadPoolExecutor
    paths = [f"/api/claimable/{env['alice']}", f"/api/miners/{env['bob']}", f"/api/claimable/{env['bob']}",
             f"/api/miners/{env['alice']}", "/api/profitability?hashrate_mhs=40"] * 8
    with ThreadPoolExecutor(16) as ex:
        out = list(ex.map(lambda p: get(env, p), paths))
    assert all("error" not in o for o in out)
    bal = str(env["tok"].functions.balanceOf(env["alice"]).call())
    assert all(o["proofBalance"] == bal for p, o in zip(paths, out) if p == f"/api/miners/{env['alice']}")
