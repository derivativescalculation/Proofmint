"""Deployment interlocks. Nothing here touches a real network: CLI refusals run against a LOCAL anvil that
reports chain id 56, signed (if ever) by anvil's public development key."""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from web3 import Web3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import deploy  # noqa: E402

DEV_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"


def test_mainnet_only_accepts_labelled_test_preset():
    deploy.check_allowed(56, "mainnet-test")
    for preset in ("devnet", "ci", "testnet", "testnet-e2e"):
        with pytest.raises(deploy.DeployRefused):
            deploy.check_allowed(56, preset)
    with pytest.raises(deploy.DeployRefused):
        deploy.check_allowed(97, "mainnet-test")
    with pytest.raises(deploy.DeployRefused):
        deploy.check_allowed(1, "mainnet-test")  # unknown chain
    deploy.check_allowed(31337, "devnet")


def test_only_the_launch_preset_deploys_the_real_token():
    for preset in deploy.ALLOWED[56]:
        cfg = {**deploy.DEFAULT_IDENTITY, **deploy.PRESETS[preset]}
        if preset in deploy.LAUNCH_PRESETS:
            assert cfg["tokenSymbol"] == "PROOF" and cfg["tokenName"] == "ProofMint"
        else:
            assert cfg["tokenSymbol"] != "PROOF" and "Test" in cfg["tokenName"]


def test_launch_parameters_are_the_approved_ones():
    p = deploy.PRESETS["mainnet-launch"]
    # Participation-tiered emission (D-020): 500 / 2,000 from 4.5 GH/s / 20,000 from 45 GH/s, no halving, 21M cap.
    assert p["maxSupply"] == 21_000_000 * 10**18 and p["halvingInterval"] == 2**64 - 1
    assert p["initialEpochReward"] == 500 * 10**18
    assert p["tierHashrate"] == [4_500_000_000, 45_000_000_000] and p["tierReward"] == [2_000 * 10**18, 20_000 * 10**18]
    assert (p["epochLength"], p["submissionGrace"]) == (3600, 600) and p["lotSize"] == 10 * 10**18
    assert p["feeBps"] == 200
    assert p["tableSize"] == 1 << 26 and p["minDifficultyFloor"] == 1 << 28 and p["targetSubmissions"] == 200
    assert p["startDelay"] == 48 * 3600


def test_cli_launch_requires_explicit_flag(fake_mainnet, tmp_path):
    r = _cli(fake_mainnet, "--preset", "mainnet-launch", "--confirm-chain", "56", tmp_path=tmp_path)
    assert r.returncode != 0 and "--launch" in r.stderr + r.stdout


def test_mainnet_test_emission_is_tiny_and_bounded():
    p = deploy.PRESETS["mainnet-test"]
    cap = 2 * p["initialEpochReward"] * p["halvingInterval"]
    assert cap == 2 * 10**18  # 2 tPROOF, ever
    assert p["minDifficultyFloor"] >= 1 << 26 and p["startDelay"] > 0


def test_cost_and_gas_price_caps():
    deploy.check_cost(56, 3_000_000, Web3.to_wei(0.05, "gwei"), Web3.to_wei(0.005, "ether"))
    with pytest.raises(deploy.DeployRefused):
        deploy.check_cost(56, 3_000_000, Web3.to_wei(2, "gwei"), None)  # gas price spike
    with pytest.raises(deploy.DeployRefused):
        deploy.check_cost(56, 3_000_000, Web3.to_wei(1, "gwei"), Web3.to_wei(0.001, "ether"))  # over budget


@pytest.fixture(scope="module")
def fake_mainnet():
    if not shutil.which("anvil"):
        pytest.skip("anvil required")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(["anvil", "--port", str(port), "--chain-id", "56", "--gas-price", "50000000",
                             "--block-base-fee-per-gas", "0", "--silent"])
    url = f"http://127.0.0.1:{port}"
    w3 = Web3(Web3.HTTPProvider(url))
    for _ in range(100):
        if w3.is_connected():
            break
        time.sleep(0.1)
    yield url
    proc.terminate()


def _cli(url, *args, tmp_path):
    env = {**os.environ, "PROOFMINT_DEPLOYER_KEY": DEV_KEY}
    return subprocess.run([sys.executable, str(ROOT / "tools/deploy.py"), "--rpc", url, "--out", str(tmp_path / "rec.json"), *args],
                          capture_output=True, text=True, env=env, cwd=ROOT)


def test_cli_refuses_without_chain_confirmation(fake_mainnet, tmp_path):
    r = _cli(fake_mainnet, "--preset", "mainnet-test", tmp_path=tmp_path)
    assert r.returncode != 0 and "--confirm-chain 56" in r.stderr + r.stdout


def test_cli_refuses_wrong_preset_on_mainnet(fake_mainnet, tmp_path):
    r = _cli(fake_mainnet, "--preset", "devnet", "--confirm-chain", "56", tmp_path=tmp_path)
    assert r.returncode != 0 and "may not be deployed on chain 56" in r.stderr + r.stdout


def test_cli_dry_run_signs_nothing(fake_mainnet, tmp_path):
    w3 = Web3(Web3.HTTPProvider(fake_mainnet))
    before = w3.eth.get_transaction_count(w3.eth.account.from_key(DEV_KEY).address)
    r = _cli(fake_mainnet, "--preset", "mainnet-test", "--dry-run", tmp_path=tmp_path)
    assert r.returncode == 0 and '"dryRun": true' in r.stdout, r.stderr
    assert w3.eth.get_transaction_count(w3.eth.account.from_key(DEV_KEY).address) == before
    assert not (tmp_path / "rec.json").exists()


def test_cli_never_prints_the_key(fake_mainnet, tmp_path):
    r = _cli(fake_mainnet, "--preset", "mainnet-test", "--dry-run", tmp_path=tmp_path)
    assert DEV_KEY[2:].lower() not in (r.stdout + r.stderr).lower()
