"""Mining lots end to end on a real local node (anvil): mine, claim (credits MiningLots), issue lots,
transfer, redeem, withdraw remainders; then the independent auditor must reconstruct everything, in
log mode and in receipt mode, and must fail when events are withheld from it."""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from eth_account import Account
from web3 import Web3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import deploy as deploy_tool  # noqa: E402
from reference import audit  # noqa: E402

# anvil's public development keys
DEPLOYER = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
ALICE = "0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a"
BOB = "0x7c852118294e51e653712a81e05800f419141751be58f605c371e15141b007a6"
LOG: list[tuple[str, str]] = []


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _send(w3, acct, fn, kind, gas=3_000_000):
    tx = fn.build_transaction({"from": acct.address, "nonce": w3.eth.get_transaction_count(acct.address),
                               "gas": gas, "gasPrice": w3.eth.gas_price, "chainId": w3.eth.chain_id})
    rc = w3.eth.wait_for_transaction_receipt(w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction))
    assert rc["status"] == 1, kind
    LOG.append((kind, "0x" + bytes(rc["transactionHash"]).hex().removeprefix("0x")))
    return rc


@pytest.fixture(scope="module")
def chain(tmp_path_factory):
    if not shutil.which("anvil") or not shutil.which("node"):
        pytest.skip("anvil and node required")
    port = _port()
    proc = subprocess.Popen(["anvil", "--port", str(port), "--silent"])
    w3 = Web3(Web3.HTTPProvider(f"http://127.0.0.1:{port}"))
    for _ in range(100):
        if w3.is_connected():
            break
        time.sleep(0.1)
    try:
        yield _scenario(w3, f"http://127.0.0.1:{port}", tmp_path_factory.mktemp("lots"))
    finally:
        proc.terminate()


def _scenario(w3, rpc, tmp):
    dep, alice, bob = Account.from_key(DEPLOYER), Account.from_key(ALICE), Account.from_key(BOB)
    rec = deploy_tool.deploy(w3, dep, "ci-lots")
    (tmp / "dep.json").write_text(json.dumps(rec))
    abi = lambda n: json.loads((ROOT / f"miner/proofminer/abi/{n}.json").read_text())
    m = w3.eth.contract(rec["ProofMining"], abi=abi("ProofMining"))
    lots = w3.eth.contract(m.functions.lots().call(), abi=abi("MiningLots"))
    tok = w3.eth.contract(m.functions.token().call(), abi=abi("ProofToken"))
    _send(w3, dep, m.functions.openEpoch(), "openEpoch")
    n = 0
    for who, k in ((alice, 3), (bob, 1)):
        for _ in range(k):
            n += 1
            _send(w3, dep, m.functions.submit(0, who.address, 0, n, 1), "submit")
    w3.provider.make_request("evm_increaseTime", [61])
    w3.provider.make_request("evm_mine", [])
    _send(w3, dep, m.functions.openEpoch(), "openEpoch")
    for who, k in ((alice, 1), (bob, 2)):
        for _ in range(k):
            n += 1
            _send(w3, dep, m.functions.submit(1, who.address, 0, n, 1), "submit")
    w3.provider.make_request("evm_increaseTime", [200])
    w3.provider.make_request("evm_mine", [])
    for e in (0, 1):
        for who in (alice, bob):
            _send(w3, dep, m.functions.claim(e, who.address), "claim")
    _send(w3, alice, lots.functions.issueLots(40), "issueLots")           # lots 1..40
    _send(w3, bob, lots.functions.issueLots(5), "issueLots")              # lots 41..45
    _send(w3, alice, lots.functions.transferFrom(alice.address, bob.address, 3), "transfer")
    _send(w3, alice, lots.functions.transferFrom(alice.address, bob.address, 4), "transfer")
    _send(w3, bob, lots.functions.redeem(3), "redeem")                    # transferred lot
    _send(w3, alice, lots.functions.redeem(1), "redeem")
    _send(w3, bob, lots.functions.redeem(41), "redeem")
    _send(w3, alice, lots.functions.withdraw(lots.functions.progress(alice.address).call(), alice.address), "withdraw")
    _send(w3, bob, lots.functions.withdraw(10**17, bob.address), "withdraw")  # partial; rest carries forward
    return {"rpc": rpc, "m": m, "lots": lots, "tok": tok, "rec": tmp / "dep.json", "alice": alice.address,
            "bob": bob.address, "w3": w3}


def _audit(chain, monkeypatch, *extra) -> int:
    monkeypatch.setattr(sys, "argv", ["audit", "--rpc", chain["rpc"], "--contract", chain["m"].address,
                                      "--deployment", str(chain["rec"]), *extra])
    with pytest.raises(SystemExit) as ex:
        audit.main()
    return ex.value.code


def _txfile(tmp_path, skip=None):
    f = tmp_path / "tx.jsonl"
    dropped = False
    with open(f, "w") as fh:
        for kind, h in LOG:
            if kind == skip and not dropped:
                dropped = True
                continue
            fh.write(json.dumps({"kind": kind, "tx": h}) + chr(10))
    return str(f)


def test_state_after_scenario(chain):
    lots, tok, a, b = chain["lots"], chain["tok"], chain["alice"], chain["bob"]
    L = lots.functions.lotSize().call()
    assert lots.functions.ownerOf(4).call() == b
    assert lots.functions.isRedeemed(3).call() and lots.functions.isRedeemed(1).call()
    assert lots.functions.progress(a).call() == 0
    assert lots.functions.outstanding().call() == 45 - 3
    held = tok.functions.balanceOf(lots.address).call()
    assert held == 42 * L + lots.functions.progress(b).call()
    fee_to = chain["m"].functions.feeRecipient().call()  # the ci-lots preset charges a 2% mining fee
    fees = tok.functions.balanceOf(fee_to).call()
    assert tok.functions.totalSupply().call() == held + tok.functions.balanceOf(a).call() + tok.functions.balanceOf(b).call() + fees
    assert 2 * 10**18 - 4 <= fees <= 2 * 10**18  # 2% of two epochs of 50 PROOF
    supply = tok.functions.totalSupply().call()
    assert 100 * 10**18 - 4 <= supply <= 100 * 10**18  # two epochs of 50, floor-rounding dust only


def test_audit_reconstructs_lots_from_logs(chain, monkeypatch, capsys):
    assert _audit(chain, monkeypatch, "--js") == 0
    out = capsys.readouterr().out
    assert "lots_issued': 45" in out and "lots_redeemed': 3" in out and "RESULT: OK" in out


def test_audit_reconstructs_lots_from_receipts(chain, monkeypatch, tmp_path):
    assert _audit(chain, monkeypatch, "--tx-files", _txfile(tmp_path)) == 0


@pytest.mark.parametrize("withheld", ["withdraw", "transfer", "redeem", "issueLots", "claim"])
def test_audit_fails_when_an_event_is_withheld(chain, monkeypatch, tmp_path, withheld):
    assert _audit(chain, monkeypatch, "--tx-files", _txfile(tmp_path, skip=withheld)) == 1


def test_audit_checks_the_mining_fee(chain, monkeypatch, capsys):
    assert _audit(chain, monkeypatch) == 0
    assert "mining fee 2%" in capsys.readouterr().out


@pytest.mark.parametrize("field,value", [("feeBps", "100"), ("feeRecipient", "0x000000000000000000000000000000000000dEaD")])
def test_audit_fails_on_a_wrong_fee_record(chain, monkeypatch, tmp_path, field, value):
    rec = json.loads(Path(chain["rec"]).read_text())
    rec["config"][field] = value
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(rec))
    monkeypatch.setattr(sys, "argv", ["audit", "--rpc", chain["rpc"], "--contract", chain["m"].address, "--deployment", str(bad)])
    with pytest.raises(SystemExit) as ex:
        audit.main()
    assert ex.value.code == 1
