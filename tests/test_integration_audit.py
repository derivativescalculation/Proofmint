"""Integration test on a real local node (anvil): deploy, mine with the CPU at difficulty 1, relay,
claim, then run the independent auditor. It must pass on honest data and FAIL on each injected
mutation, which shows the auditor actually checks what it claims to check.

    python -m pytest tests -q        (needs Foundry's anvil and Node.js; contracts must be built)
"""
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
from reference.protocol import check, job_header  # noqa: E402

# Anvil's well-known public development keys (never hold value).
DEPLOYER = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
RELAYER = "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d"
ALICE = "0x00000000000000000000000000000000000A11cE"
BOB = "0x0000000000000000000000000000000000000B0b"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def chain(tmp_path_factory):
    if not shutil.which("anvil") or not shutil.which("node"):
        pytest.skip("anvil and node are required")
    port = _free_port()
    proc = subprocess.Popen(["anvil", "--port", str(port), "--silent"])
    rpc = f"http://127.0.0.1:{port}"
    w3 = Web3(Web3.HTTPProvider(rpc))
    for _ in range(100):
        if w3.is_connected():
            break
        time.sleep(0.1)
    try:
        yield _scenario(w3, rpc, tmp_path_factory.mktemp("audit"))
    finally:
        proc.terminate()


SENT: list[tuple[str, str]] = []  # (kind, tx hash) of every scenario transaction


def _send(w3, acct, fn, gas=1_500_000):
    tx = fn.build_transaction({"from": acct.address, "nonce": w3.eth.get_transaction_count(acct.address),
                               "gas": gas, "gasPrice": w3.eth.gas_price, "chainId": w3.eth.chain_id})
    rcpt = w3.eth.wait_for_transaction_receipt(w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction))
    assert rcpt["status"] == 1
    SENT.append((fn.fn_name, "0x" + bytes(rcpt["transactionHash"]).hex().removeprefix("0x")))
    return rcpt


def _scenario(w3, rpc, tmp: Path) -> dict:
    deployer, relayer = Account.from_key(DEPLOYER), Account.from_key(RELAYER)
    rec = deploy_tool.deploy(w3, deployer, "ci")
    rec_path = tmp / "deployment.json"
    rec_path.write_text(json.dumps(rec))
    abi = json.loads((ROOT / "miner/proofminer/abi/ProofMining.json").read_text())
    m = w3.eth.contract(rec["ProofMining"], abi=abi)
    _send(w3, deployer, m.functions.openEpoch())

    # Epoch 0: Alice x2 and Bob x1 at difficulty 1 (submitted by the deployer key), plus one real
    # difficulty-4 proof for Bob, found on the CPU and relayed with a 25% tip (tip work = 1).
    for who, nonce in ((ALICE, 1), (ALICE, 2), (BOB, 7)):
        _send(w3, deployer, m.functions.submit(0, who, 0, nonce, 1))
    challenge = m.functions.epochState(0).call()[0]
    header = job_header(w3.eth.chain_id, rec["ProofMining"], 0, challenge, BOB, 2500, 4)
    nonce = next(n for n in range(10_000) if check(header, n, 0, 1 << 26, 4)[0])
    _send(w3, relayer, m.functions.submit(0, BOB, 2500, nonce, 4))
    # Move into epoch 1, submit a grace-window proof for epoch 0 and a proof for epoch 1.
    w3.provider.make_request("evm_increaseTime", [61])
    w3.provider.make_request("evm_mine", [])
    _send(w3, deployer, m.functions.openEpoch())
    _send(w3, deployer, m.functions.submit(0, ALICE, 0, 3, 1))
    _send(w3, deployer, m.functions.submit(1, BOB, 0, 9, 1))
    # Close both windows and claim everything.
    w3.provider.make_request("evm_increaseTime", [200])
    w3.provider.make_request("evm_mine", [])
    for e, who in ((0, ALICE), (0, BOB), (0, relayer.address), (1, BOB)):
        _send(w3, deployer, m.functions.claim(e, who), gas=200_000)
    return {"rpc": rpc, "contract": rec["ProofMining"], "record": rec_path, "w3": w3, "m": m}


def _run_audit(chain, *extra, monkeypatch=None) -> int:
    argv = ["audit", "--rpc", chain["rpc"], "--contract", chain["contract"], "--deployment", str(chain["record"]), *extra]
    if monkeypatch:
        monkeypatch.setattr(sys, "argv", argv)
    else:
        sys.argv = argv
    with pytest.raises(SystemExit) as exit_:
        audit.main()
    return exit_.value.code


def test_balances_follow_pro_rata_work(chain):
    m, w3 = chain["m"], chain["w3"]
    tok = w3.eth.contract(m.functions.token().call(), abi=json.loads((ROOT / "miner/proofminer/abi/ProofToken.json").read_text()))
    bal = lambda a: tok.functions.balanceOf(Web3.to_checksum_address(a)).call()
    # Epoch 0 work: Alice 3, Bob 1 + (4 - 1), relayer 1 (25% tip of 4) -> total 8. Epoch 1: Bob alone.
    relayer = Account.from_key(RELAYER).address
    assert bal(ALICE) == 50 * 10**18 * 3 // 8
    assert bal(BOB) == 50 * 10**18 * 4 // 8 + 50 * 10**18
    assert bal(relayer) == 50 * 10**18 * 1 // 8
    assert tok.functions.totalSupply().call() == bal(ALICE) + bal(BOB) + bal(relayer)


def test_audit_passes_on_honest_chain_with_js_crosscheck(chain, monkeypatch, capsys):
    assert _run_audit(chain, "--js", monkeypatch=monkeypatch) == 0
    out = capsys.readouterr().out
    assert "RESULT: OK" in out and "JS cross-check: 6 hits" in out


def test_audit_detects_wrong_hit_function(chain, monkeypatch):
    real = audit.ref_hit
    monkeypatch.setattr(audit, "ref_hit", lambda *a: real(*a) ^ 1)
    assert _run_audit(chain, monkeypatch=monkeypatch) == 1


def test_audit_detects_wrong_header_derivation(chain, monkeypatch):
    real = audit.job_header
    monkeypatch.setattr(audit, "job_header", lambda c, addr, e, ch, b, t, d: real(c, addr, e, ch, b, (t + 1) % 10_000, d))
    assert _run_audit(chain, monkeypatch=monkeypatch) == 1


def test_audit_detects_config_mismatch(chain, monkeypatch, tmp_path):
    rec = json.loads(Path(chain["record"]).read_text())
    rec["config"]["minDifficultyFloor"] = "2"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(rec))
    monkeypatch.setitem(chain, "record", bad)
    assert _run_audit(chain, monkeypatch=monkeypatch) == 1


def test_audit_detects_wrong_challenge_rule(chain, monkeypatch):
    real = audit.keccak
    calls = {"n": 0}

    def skewed(data):
        # Corrupt only the 4-word challenge preimage (prev, entropy, epoch, parent = 128 bytes).
        return real(data + b"\x01") if len(data) == 128 else real(data)

    monkeypatch.setattr(audit, "keccak", skewed)
    assert _run_audit(chain, monkeypatch=monkeypatch) == 1


def test_contract_rejects_tampering_on_chain(chain):
    m, w3 = chain["m"], chain["w3"]
    acct = Account.from_key(DEPLOYER)
    current = m.functions.currentEpoch().call()
    _send(w3, acct, m.functions.openEpoch())
    _send(w3, acct, m.functions.submit(current, ALICE, 0, 1, 1))
    for args in ((current, ALICE, 0, 1, 1),            # duplicate
                 (current, ALICE, 0, 2, 1 << 128),     # insufficient work
                 (0, ALICE, 0, 99, 1),                 # window closed
                 (current + 5, ALICE, 0, 1, 1)):       # unopened epoch
        with pytest.raises(Exception):
            m.functions.submit(*args).call({"from": acct.address})


def _txfile(tmp_path, skip_kind=None):
    f = tmp_path / "txs.jsonl"
    skipped = False
    with open(f, "w") as fh:
        for kind, h in SENT:
            if kind == skip_kind and not skipped:
                skipped = True
                continue
            fh.write(json.dumps({"kind": kind, "tx": h}) + chr(10))
    return str(f)


def test_receipt_based_audit_passes_with_all_transactions(chain, monkeypatch, tmp_path):
    assert _run_audit(chain, "--tx-files", _txfile(tmp_path), "--js", monkeypatch=monkeypatch) == 0


def test_receipt_based_audit_detects_a_missing_proof(chain, monkeypatch, tmp_path):
    # Withholding one submit receipt must break the proofCount / epoch-submission completeness proof.
    assert _run_audit(chain, "--tx-files", _txfile(tmp_path, skip_kind="submit"), monkeypatch=monkeypatch) == 1


def test_receipt_based_audit_detects_a_missing_claim(chain, monkeypatch, tmp_path):
    assert _run_audit(chain, "--tx-files", _txfile(tmp_path, skip_kind="claim"), monkeypatch=monkeypatch) == 1
