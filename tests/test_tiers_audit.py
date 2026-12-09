"""Participation-tiered emission on a real local chain: 60 work units in epoch 0 (1 H/s) unlock the 100 PROOF
tier in epoch 1; the independent auditor re-derives the hashrate, the tier, the cap trimming and every claim."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from eth_account import Account
from web3 import Web3

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
import deploy as deploy_tool  # noqa: E402
from reference import audit  # noqa: E402
from test_indexer_api import DEPLOYER, ALICE, BOB, _port, _send  # noqa: E402


@pytest.fixture(scope="module")
def chain(tmp_path_factory):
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
    try:
        dep, alice, bob = Account.from_key(DEPLOYER), Account.from_key(ALICE), Account.from_key(BOB)
        rec = deploy_tool.deploy(w3, dep, "ci-tiers")
        m = w3.eth.contract(rec["ProofMining"], abi=json.loads((ROOT / "miner/proofminer/abi/ProofMining.json").read_text()))
        f = m.functions
        g = f.genesis().call()
        _send(w3, dep, f.openEpoch())
        for n in range(60):  # 60 work in a 60 s epoch = 1 H/s
            _send(w3, dep, f.submit(0, alice.address, 0, n + 1, 1))
        w3.provider.make_request("evm_setNextBlockTimestamp", [g + 60])
        _send(w3, dep, f.openEpoch())
        for n in range(3):
            _send(w3, dep, f.submit(1, bob.address if n else alice.address, 0, 100 + n, 1))
        w3.provider.make_request("evm_setNextBlockTimestamp", [g + 3 * 60 + 25])
        _send(w3, dep, f.openEpoch())  # epoch 3 after an idle epoch 2: base tier again
        for e, who in ((0, alice), (1, alice), (1, bob)):
            _send(w3, dep, f.claim(e, who.address))
        path = tmp_path_factory.mktemp("tiers") / "dep.json"
        path.write_text(json.dumps(rec))
        yield {"rpc": rpc, "m": m, "rec": rec, "path": path, "w3": w3, "dep": dep}
    finally:
        proc.terminate()


def _audit(chain, monkeypatch, record):
    monkeypatch.setattr(sys, "argv", ["audit", "--rpc", chain["rpc"], "--contract", chain["m"].address, "--deployment", str(record)])
    with pytest.raises(SystemExit) as ex:
        audit.main()
    return ex.value.code


def test_tiers_follow_previous_epoch_work(chain):
    f = chain["m"].functions
    assert [f.epochState(e).call()[4] for e in (0, 1, 3)] == [50 * 10**18, 100 * 10**18, 50 * 10**18]
    assert f.emissionAssigned().call() == 200 * 10**18
    tok = chain["w3"].eth.contract(f.token().call(), abi=json.loads((ROOT / "miner/proofminer/abi/ProofToken.json").read_text()))
    supply = tok.functions.totalSupply().call()  # epochs 0 and 1 claimed; epoch 3 has no work yet
    assert 150 * 10**18 - 2 <= supply <= 150 * 10**18  # pro-rata floor rounding leaves at most 1 wei per claim


def test_audit_rederives_tiers(chain, monkeypatch, capsys):
    assert _audit(chain, monkeypatch, chain["path"]) == 0
    assert "RESULT: OK" in capsys.readouterr().out


@pytest.mark.parametrize("field,value", [("tierHashrate", ["2"]), ("tierReward", ["1"]), ("maxSupply", "999")])
def test_audit_rejects_a_wrong_tier_record(chain, monkeypatch, tmp_path, field, value):
    rec = json.loads(chain["path"].read_text())
    rec["config"][field] = value
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(rec))
    assert _audit(chain, monkeypatch, bad) == 1
