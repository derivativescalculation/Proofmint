"""Deploys ProofMining (which deploys ProofToken) and writes deployments/<chainId>.json.

    python tools/deploy.py --rpc https://data-seed-prebsc-1-s1.bnbchain.org:8545 --preset testnet-e2e

The deployer key is read from $PROOFMINT_DEPLOYER_KEY, or from that line in the git-ignored
.env file. It is never printed or written anywhere. Preset values are prototype parameters, not
tokenomics.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from eth_account import Account
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "miner"))
from proofminer.keyenv import load_key  # noqa: E402

PRESETS = {
    # Fast epochs for local end-to-end testing.
    "devnet": dict(epochLength=120, submissionGrace=30, tableSize=1 << 26, initialEpochReward=50 * 10**18,
                   halvingInterval=1000, minDifficultyFloor=1 << 20, targetSubmissions=8, startDelay=0),
    # CPU-minable parameters for automated integration tests (difficulty 1 accepts any nonce).
    "ci": dict(epochLength=60, submissionGrace=20, tableSize=1 << 26, initialEpochReward=50 * 10**18,
               halvingInterval=1000, minDifficultyFloor=1, targetSubmissions=1_000_000, startDelay=0),
    # BSC testnet end-to-end validation: short epochs so a session sees several epochs and claims.
    "testnet-e2e": dict(epochLength=300, submissionGrace=90, tableSize=1 << 26, initialEpochReward=100 * 10**18,
                        halvingInterval=100_000, minDifficultyFloor=1 << 26, targetSubmissions=50, startDelay=60),
    # Longer-running public testnet shape: 1 h epochs, 10 min grace.
    "testnet": dict(epochLength=3600, submissionGrace=600, tableSize=1 << 26, initialEpochReward=1000 * 10**18,
                    halvingInterval=8760, minDifficultyFloor=1 << 28, targetSubmissions=200, startDelay=600),
}

FIELDS = ["epochLength", "submissionGrace", "tableSize", "initialEpochReward", "halvingInterval",
          "minDifficultyFloor", "targetSubmissions", "startTime"]


def deploy(w3: Web3, account, preset: str, start_time: int | None = None) -> dict:
    art = json.loads((ROOT / "contracts/out/ProofMining.sol/ProofMining.json").read_text())
    p = dict(PRESETS[preset])
    delay = p.pop("startDelay")
    if start_time is None:
        start_time = w3.eth.get_block("latest")["timestamp"] + delay if delay else 0
    cfg = {**p, "startTime": start_time}
    factory = w3.eth.contract(abi=art["abi"], bytecode=art["bytecode"]["object"])
    tx = factory.constructor(tuple(cfg[k] for k in FIELDS)).build_transaction({
        "from": account.address, "nonce": w3.eth.get_transaction_count(account.address, "pending"),
        "gasPrice": w3.eth.gas_price, "chainId": w3.eth.chain_id,
    })
    tx_hash = w3.eth.send_raw_transaction(account.sign_transaction(tx).raw_transaction)
    rcpt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=300)
    if rcpt["status"] != 1:
        raise RuntimeError(f"deployment reverted: {tx_hash.hex()}")
    mining = w3.eth.contract(rcpt["contractAddress"], abi=art["abi"])
    return {
        "chainId": w3.eth.chain_id, "preset": preset,
        "ProofMining": rcpt["contractAddress"], "ProofToken": mining.functions.token().call(),
        "deployer": account.address, "txHash": "0x" + bytes(tx_hash).hex().removeprefix("0x"),
        "block": rcpt["blockNumber"], "gasUsed": rcpt["gasUsed"],
        "genesis": mining.functions.genesis().call(),
        "config": {k: str(cfg[k]) for k in FIELDS},
        "deployedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--rpc", required=True)
    p.add_argument("--preset", choices=PRESETS, default="devnet")
    p.add_argument("--out", type=Path, help="defaults to deployments/<chainId>.json")
    p.add_argument("--start-in", type=int, help="override the preset: start mining this many seconds after the latest block")
    args = p.parse_args()

    key = load_key("PROOFMINT_DEPLOYER_KEY") or sys.exit("set PROOFMINT_DEPLOYER_KEY (environment or .env)")
    w3 = Web3(Web3.HTTPProvider(args.rpc, request_kwargs={"timeout": 60}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)  # BSC extraData > 32 bytes
    account = Account.from_key(key)
    del key
    bal = w3.eth.get_balance(account.address)
    print(f"chain {w3.eth.chain_id} | deployer {account.address} | balance {Web3.from_wei(bal, 'ether')} | preset {args.preset}")
    start = None if args.start_in is None else w3.eth.get_block("latest")["timestamp"] + args.start_in
    record = deploy(w3, account, args.preset, start)
    out = args.out or ROOT / "deployments" / f"{record['chainId']}.json"
    out.write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record, indent=2))
    print(f"-> {out}")


if __name__ == "__main__":
    main()
