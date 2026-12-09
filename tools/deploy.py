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

LAUNCH_FEE_BPS = 200  # 2% of every claimed mining reward to the treasury wallet (owner decision, 2026-12-08)
PRESETS = {
    # Fast epochs for local end-to-end testing.
    "devnet": dict(epochLength=120, submissionGrace=30, tableSize=1 << 26, initialEpochReward=50 * 10**18,
                   halvingInterval=1000, minDifficultyFloor=1 << 20, targetSubmissions=8, startDelay=0,
                   lotSize=5 * 10**17),
    # Local multi-worker tests: 512 MiB table so several device workers fit on one GPU.
    "devnet-small": dict(epochLength=120, submissionGrace=30, tableSize=1 << 24, initialEpochReward=50 * 10**18,
                         halvingInterval=1000, minDifficultyFloor=1 << 20, targetSubmissions=8, startDelay=0),
    # CPU-minable parameters for automated integration tests (difficulty 1 accepts any nonce).
    "ci": dict(epochLength=60, submissionGrace=20, tableSize=1 << 26, initialEpochReward=50 * 10**18,
               halvingInterval=1000, minDifficultyFloor=1, targetSubmissions=1_000_000, startDelay=0),
    "ci-lots": dict(epochLength=60, submissionGrace=20, tableSize=1 << 26, initialEpochReward=50 * 10**18,
                    halvingInterval=1000, minDifficultyFloor=1, targetSubmissions=1_000_000, startDelay=0,
                    lotSize=5 * 10**17, feeBps=200, tierHashrate=[10**12], tierReward=[10**21]),
    "ci-tiers": dict(epochLength=60, submissionGrace=20, tableSize=1 << 26, initialEpochReward=50 * 10**18,
                     halvingInterval=2**64 - 1, minDifficultyFloor=1, targetSubmissions=1_000_000, startDelay=0,
                     tokenName="ProofMint", tokenSymbol="PROOF", lotSize=0, feeBps=200, maxSupply=1_000 * 10**18,
                     tierHashrate=[1], tierReward=[100 * 10**18]),
    # BSC testnet end-to-end validation: short epochs so a session sees several epochs and claims.
    "testnet-e2e": dict(epochLength=300, submissionGrace=90, tableSize=1 << 26, initialEpochReward=100 * 10**18,
                        halvingInterval=100_000, minDifficultyFloor=1 << 26, targetSubmissions=50, startDelay=60),
    # Longer-running public testnet shape: 1 h epochs, 10 min grace.
    "testnet": dict(epochLength=3600, submissionGrace=600, tableSize=1 << 26, initialEpochReward=1000 * 10**18,
                    halvingInterval=8760, minDifficultyFloor=1 << 28, targetSubmissions=200, startDelay=600),
    # BSC MAINNET end-to-end test with a deliberately worthless, clearly labelled test token:
    # 1 tPROOF in epoch 0, halving every epoch, cap 2 tPROOF. Not the $PROOF launch.
    "mainnet-test": dict(epochLength=300, submissionGrace=90, tableSize=1 << 26, initialEpochReward=10**18,
                         halvingInterval=1, minDifficultyFloor=1 << 26, targetSubmissions=50, startDelay=150,
                         tokenName="ProofMint Test", tokenSymbol="tPROOF", lotSize=0),
    # THE $PROOF LAUNCH (owner's decisions, 2026-12-08): 21,000,000 PROOF cap, 100% mined, 1 h epochs + 10 min
    # grace, 300 PROOF per epoch halving every 35,000 epochs (~4 years), 10 PROOF lots, N = 2^26, floor 2^28,
    # 200 target proofs per epoch, mining starts 48 h after deployment. Requires --launch to deploy.
    # Participation-tiered emission (D-020): the reward of each hourly epoch follows the previous epoch's verified
    # network hashrate; no halving; emission stops at the 21M cap.
    "mainnet-launch": dict(epochLength=3600, submissionGrace=600, tableSize=1 << 26, initialEpochReward=500 * 10**18,
                           halvingInterval=2**64 - 1, minDifficultyFloor=1 << 28, targetSubmissions=200,
                           startDelay=48 * 3600, tokenName="ProofMint", tokenSymbol="PROOF", lotSize=10 * 10**18,
                           feeBps=LAUNCH_FEE_BPS, maxSupply=21_000_000 * 10**18,
                           tierHashrate=[4_500_000_000, 45_000_000_000], tierReward=[2_000 * 10**18, 20_000 * 10**18]),
}
LAUNCH_PRESETS = {"mainnet-launch"}
DEFAULT_IDENTITY = {"tokenName": "ProofMint", "tokenSymbol": "PROOF", "lotSize": 0,
                    "feeRecipient": "0x0000000000000000000000000000000000000000", "feeBps": 0,
                    "maxSupply": 0, "tierHashrate": [], "tierReward": []}

# Which presets may be deployed on which chains. BSC mainnet (56) only accepts the labelled test token;
# there is deliberately no $PROOF launch preset until tokenomics and an external audit are complete.
ALLOWED = {56: {"mainnet-test", "mainnet-launch"}, 97: {"testnet-e2e", "testnet"}}
LOCAL_CHAINS = {31337}
MAINNET_MAX_GAS_PRICE = Web3.to_wei(1, "gwei")


class DeployRefused(Exception):
    pass


def check_allowed(chain_id: int, preset: str) -> None:
    if chain_id in LOCAL_CHAINS:
        return
    allowed = ALLOWED.get(chain_id)
    if allowed is None:
        raise DeployRefused(f"chain {chain_id} is not a known ProofMint deployment target")
    if preset not in allowed:
        raise DeployRefused(f"preset '{preset}' may not be deployed on chain {chain_id} (allowed: {sorted(allowed)})")


def check_cost(chain_id: int, gas: int, gas_price: int, max_cost_wei: int | None) -> int:
    if chain_id == 56 and gas_price > MAINNET_MAX_GAS_PRICE:
        raise DeployRefused(f"gas price {gas_price / 1e9} gwei exceeds the {MAINNET_MAX_GAS_PRICE / 1e9} gwei safety limit")
    cost = gas * gas_price
    if max_cost_wei is not None and cost > max_cost_wei:
        raise DeployRefused(f"estimated cost {Web3.from_wei(cost, 'ether')} BNB exceeds the cap {Web3.from_wei(max_cost_wei, 'ether')}")
    return cost

FIELDS = ["epochLength", "submissionGrace", "tableSize", "initialEpochReward", "halvingInterval",
          "minDifficultyFloor", "targetSubmissions", "startTime", "tokenName", "tokenSymbol", "lotSize",
          "feeRecipient", "feeBps", "maxSupply", "tierHashrate", "tierReward"]


def deploy(w3: Web3, account, preset: str, start_time: int | None = None, max_cost_wei: int | None = None,
           dry_run: bool = False, launch: bool = False, fee_recipient: str | None = None) -> dict:
    check_allowed(w3.eth.chain_id, preset)
    if preset in LAUNCH_PRESETS and not (launch or dry_run):
        raise DeployRefused(f"'{preset}' deploys the real, immutable $PROOF contracts: pass --launch to confirm")
    if preset in LAUNCH_PRESETS and PRESETS[preset].get("feeBps") and not fee_recipient:
        raise DeployRefused(f"'{preset}' has a mining fee: pass --fee-recipient (the treasury wallet)")
    art = json.loads((ROOT / "contracts/out/ProofMining.sol/ProofMining.json").read_text())
    p = {**DEFAULT_IDENTITY, **PRESETS[preset]}
    delay = p.pop("startDelay")
    if start_time is None:
        start_time = w3.eth.get_block("latest")["timestamp"] + delay if delay else 0
    cfg = {**p, "startTime": start_time}
    if cfg["feeBps"]:  # local/CI presets default the fee recipient to the deployer
        cfg["feeRecipient"] = Web3.to_checksum_address(fee_recipient or account.address)
    factory = w3.eth.contract(abi=art["abi"], bytecode=art["bytecode"]["object"])
    gas_price = w3.eth.gas_price
    tx = factory.constructor(tuple(cfg[k] for k in FIELDS)).build_transaction({
        "from": account.address, "nonce": w3.eth.get_transaction_count(account.address, "pending"),
        "gasPrice": gas_price, "chainId": w3.eth.chain_id,
    })
    cost = check_cost(w3.eth.chain_id, tx["gas"], gas_price, max_cost_wei)
    if dry_run:
        return {"dryRun": True, "chainId": w3.eth.chain_id, "preset": preset, "gas": tx["gas"], "gasPrice": gas_price,
                "costWei": cost, "config": {k: [str(x) for x in cfg[k]] if isinstance(cfg[k], list) else str(cfg[k]) for k in FIELDS}}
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
        "config": {k: [str(x) for x in cfg[k]] if isinstance(cfg[k], list) else str(cfg[k]) for k in FIELDS},
        "deployedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--rpc", required=True)
    p.add_argument("--preset", choices=PRESETS, default="devnet")
    p.add_argument("--out", type=Path, help="defaults to deployments/<chainId>.json")
    p.add_argument("--start-in", type=int, help="override the preset: start mining this many seconds after the latest block")
    p.add_argument("--dry-run", action="store_true", help="estimate gas and cost, sign nothing")
    p.add_argument("--confirm-chain", type=int, help="required for non-local chains: must equal the RPC's chain id")
    p.add_argument("--max-cost-bnb", type=float, default=0.005, help="refuse if the deployment would cost more")
    p.add_argument("--force", action="store_true", help="overwrite an existing deployment record")
    p.add_argument("--launch", action="store_true", help="confirm deploying the real $PROOF launch preset")
    p.add_argument("--fee-recipient", help="receives the mining fee (required for the launch preset)")
    args = p.parse_args()

    key = load_key("PROOFMINT_DEPLOYER_KEY") or sys.exit("set PROOFMINT_DEPLOYER_KEY (environment or .env)")
    w3 = Web3(Web3.HTTPProvider(args.rpc, request_kwargs={"timeout": 60}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)  # BSC extraData > 32 bytes
    account = Account.from_key(key)
    del key
    chain_id = w3.eth.chain_id
    bal = w3.eth.get_balance(account.address)
    print(f"chain {chain_id} | deployer {account.address} | balance {Web3.from_wei(bal, 'ether')} | preset {args.preset}")
    if chain_id not in LOCAL_CHAINS and args.confirm_chain != chain_id and not args.dry_run:
        sys.exit(f"refusing: pass --confirm-chain {chain_id} to deploy on chain {chain_id}")
    out = args.out or ROOT / "deployments" / f"{chain_id}.json"
    if out.exists() and not args.force and not args.dry_run:
        sys.exit(f"refusing: {out} already exists (use --out or --force)")
    start = None if args.start_in is None else w3.eth.get_block("latest")["timestamp"] + args.start_in
    try:
        record = deploy(w3, account, args.preset, start, Web3.to_wei(args.max_cost_bnb, "ether"), args.dry_run, args.launch,
                        args.fee_recipient)
    except DeployRefused as exc:
        sys.exit(f"refusing: {exc}")
    if args.dry_run:
        print(json.dumps(record, indent=2))
        return
    out.write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record, indent=2))
    print(f"-> {out}")


if __name__ == "__main__":
    main()
