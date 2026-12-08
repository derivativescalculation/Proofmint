"""Deploys ProofMining (which deploys ProofToken) and records the address.

    python tools/deploy.py --rpc http://127.0.0.1:8545 --preset devnet

The deployer key comes from $PROOFMINT_DEPLOYER_KEY. Presets are prototype parameters, not tokenomics.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from eth_account import Account
from web3 import Web3

ROOT = Path(__file__).resolve().parents[1]

PRESETS = {
    # Fast epochs for local end-to-end testing.
    "devnet": dict(epochLength=120, submissionGrace=30, tableSize=1 << 26, initialEpochReward=50 * 10**18,
                   halvingInterval=1000, minDifficultyFloor=1 << 20, targetSubmissions=8),
    # Placeholder testnet shape: 1 h epochs, 10 min grace. Rewards are meaningless test values.
    "testnet": dict(epochLength=3600, submissionGrace=600, tableSize=1 << 26, initialEpochReward=1000 * 10**18,
                    halvingInterval=8760, minDifficultyFloor=1 << 28, targetSubmissions=200),
}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--rpc", required=True)
    p.add_argument("--preset", choices=PRESETS, default="devnet")
    args = p.parse_args()

    key = os.environ.get("PROOFMINT_DEPLOYER_KEY") or sys.exit("set $PROOFMINT_DEPLOYER_KEY")
    w3 = Web3(Web3.HTTPProvider(args.rpc))
    acct = Account.from_key(key)
    art = json.loads((ROOT / "contracts/out/ProofMining.sol/ProofMining.json").read_text())
    factory = w3.eth.contract(abi=art["abi"], bytecode=art["bytecode"]["object"])
    cfg = PRESETS[args.preset]
    fields = [i["name"] for i in next(x for x in art["abi"] if x["type"] == "constructor")["inputs"][0]["components"]]
    tx = factory.constructor(tuple(cfg[f] for f in fields)).build_transaction({
        "from": acct.address, "nonce": w3.eth.get_transaction_count(acct.address),
        "gasPrice": w3.eth.gas_price, "chainId": w3.eth.chain_id,
    })
    rcpt = w3.eth.wait_for_transaction_receipt(
        w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction), timeout=180
    )
    mining = w3.eth.contract(rcpt["contractAddress"], abi=art["abi"])
    out = {"chainId": w3.eth.chain_id, "ProofMining": rcpt["contractAddress"],
           "ProofToken": mining.functions.token().call(), "block": rcpt["blockNumber"],
           "preset": args.preset, "config": {k: str(v) for k, v in cfg.items()}}
    path = ROOT / "deployments" / f"{w3.eth.chain_id}.json"
    path.write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=2))
    print(f"deploy gas {rcpt['gasUsed']:,} -> {path}")


if __name__ == "__main__":
    main()
