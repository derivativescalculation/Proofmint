"""Deploys the complete ProofMint system and records it in deployments/<chainId>-system.json:

  ProofMining (+ ProofToken + MiningLots)   via tools/deploy.py presets and interlocks
  Treasury(owner, delay)                    receives marketplace fees
  ProofMarket(PROOF order book)             PROOF vs USDT / USDC / WBNB
  LotMarket(lot listings + any-lot bids)    lots vs USDT / USDC / WBNB

    python tools/deploy_system.py --rpc URL --preset mainnet-launch --confirm-chain 56 --launch \\
        --treasury-owner 0xYourSafeOrWallet

Local chains (31337) get mock USDT/USDC/WBNB. Every deployed contract's runtime bytecode is compared with
the local build (immutables masked). The deployer key comes from PROOFMINT_DEPLOYER_KEY (environment or
git-ignored .env) and is never printed.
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
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "miner"))
import deploy as core  # noqa: E402
from proofminer.keyenv import load_key  # noqa: E402

OUT = ROOT / "contracts/out"
QUOTES = {
    56: {"USDT": "0x55d398326f99059fF775485246999027B3197955", "USDC": "0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d",
         "WBNB": "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c"},
}
FEE_BPS = 50                     # 0.5% taker fee (owner's illustrative value; immutable once deployed)
TREASURY_DELAY = 48 * 3600       # timelock on every treasury payout
MIN_ORDER = 10**16               # 0.01 PROOF minimum order on the PROOF order book


def artifact(name: str, file: str | None = None) -> dict:
    """Foundry artifact; contracts built only under the via-IR profile are named <name>.via-ir.json."""
    d = OUT / f"{file or name}.sol"
    for candidate in (f"{name}.json", f"{name}.default.json", f"{name}.via-ir.json"):
        if (d / candidate).exists():
            return json.loads((d / candidate).read_text())
    raise FileNotFoundError(f"no Foundry artifact for {name} in {d} (run forge build)")


def send_deploy(w3: Web3, acct, name: str, args: list, file: str | None = None) -> tuple[str, dict]:
    art = artifact(name, file)
    c = w3.eth.contract(abi=art["abi"], bytecode=art["bytecode"]["object"])
    tx = c.constructor(*args).build_transaction({"from": acct.address, "chainId": w3.eth.chain_id,
                                                  "nonce": w3.eth.get_transaction_count(acct.address, "pending"),
                                                  "gasPrice": w3.eth.gas_price})
    if w3.eth.chain_id not in core.LOCAL_CHAINS:  # spend caps apply to real networks only
        core.check_cost(w3.eth.chain_id, tx["gas"], tx["gasPrice"], Web3.to_wei(0.003, "ether"))
    h = w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction)
    rc = w3.eth.wait_for_transaction_receipt(h, timeout=300)
    if rc["status"] != 1:
        raise RuntimeError(f"{name} deployment reverted: {h.hex()}")
    return rc["contractAddress"], {"tx": "0x" + bytes(h).hex().removeprefix("0x"), "block": rc["blockNumber"], "gasUsed": rc["gasUsed"]}


def verify_runtime(w3: Web3, address: str, name: str, file: str | None = None) -> None:
    art = artifact(name, file)
    want = bytearray(bytes.fromhex(art["deployedBytecode"]["object"].removeprefix("0x")))
    got = bytearray(w3.eth.get_code(address))
    for refs in art["deployedBytecode"].get("immutableReferences", {}).values():
        for r in refs:
            want[r["start"]:r["start"] + r["length"]] = b"\0" * r["length"]
            got[r["start"]:r["start"] + r["length"]] = b"\0" * r["length"]
    if want != got:
        raise RuntimeError(f"{name} at {address}: on-chain runtime bytecode differs from the local build")
    print(f"  [ok] {name} {address}: runtime bytecode matches the build ({len(got)} bytes)")


def deploy_system(w3: Web3, acct, preset: str, treasury_owner: str, start_time: int | None = None,
                  launch: bool = False) -> dict:
    chain = w3.eth.chain_id
    cap = None if chain in core.LOCAL_CHAINS else Web3.to_wei(0.003, "ether")
    # The mining fee (if the preset has one) goes to the treasury owner's wallet.
    rec = core.deploy(w3, acct, preset, start_time, max_cost_wei=cap, launch=launch, fee_recipient=treasury_owner)
    mining = w3.eth.contract(rec["ProofMining"], abi=artifact("ProofMining")["abi"])
    lots = mining.functions.lots().call()
    if int(lots, 16) == 0:
        raise RuntimeError("system deployments require mining lots (lotSize > 0)")
    rec["MiningLots"] = lots
    if chain in QUOTES:
        quotes = QUOTES[chain]
    else:  # local chains: mock quote tokens
        quotes = {}
        for sym in ("USDT", "USDC", "WBNB"):
            quotes[sym], _ = send_deploy(w3, acct, "MockERC20", [sym, sym, 18])
    rec["quotes"] = quotes
    deps = {}
    rec["Treasury"], deps["Treasury"] = send_deploy(w3, acct, "Treasury", [Web3.to_checksum_address(treasury_owner), TREASURY_DELAY])
    q = list(quotes.values())
    rec["ProofMarket"], deps["ProofMarket"] = send_deploy(w3, acct, "ProofMarket", [rec["ProofToken"], rec["Treasury"], FEE_BPS, MIN_ORDER, q])
    rec["LotMarket"], deps["LotMarket"] = send_deploy(w3, acct, "LotMarket", [lots, rec["Treasury"], FEE_BPS, q])
    rec["systemTxs"] = deps
    rec["marketConfig"] = {"takerFeeBps": FEE_BPS, "treasuryDelaySeconds": TREASURY_DELAY, "minOrderProof": str(MIN_ORDER),
                           "treasuryOwner": Web3.to_checksum_address(treasury_owner)}
    time.sleep(2)
    for name, addr in (("ProofMining", rec["ProofMining"]), ("ProofToken", rec["ProofToken"]), ("MiningLots", lots),
                       ("Treasury", rec["Treasury"]), ("ProofMarket", rec["ProofMarket"]), ("LotMarket", rec["LotMarket"])):
        verify_runtime(w3, addr, name)
    return rec


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rpc", required=True)
    ap.add_argument("--preset", required=True, choices=core.PRESETS)
    ap.add_argument("--treasury-owner", required=True, help="address that controls the fee treasury (use a Safe)")
    ap.add_argument("--confirm-chain", type=int)
    ap.add_argument("--launch", action="store_true")
    ap.add_argument("--start-in", type=int, help="mining opens this many seconds after the latest block")
    ap.add_argument("--start-at", type=int, help="mining opens at this exact unix time (UTC)")
    ap.add_argument("--market-delay-days", type=int, default=7, help="website market gate after mining opens (D-021)")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    key = load_key("PROOFMINT_DEPLOYER_KEY") or sys.exit("set PROOFMINT_DEPLOYER_KEY (environment or .env)")
    w3 = Web3(Web3.HTTPProvider(args.rpc, request_kwargs={"timeout": 60}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
    acct = Account.from_key(key)
    del key
    chain = w3.eth.chain_id
    if chain not in core.LOCAL_CHAINS and args.confirm_chain != chain:
        sys.exit(f"refusing: pass --confirm-chain {chain} to deploy on chain {chain}")
    out = args.out or ROOT / "deployments" / f"{chain}-system.json"
    if out.exists():
        sys.exit(f"refusing: {out} already exists")
    print(f"chain {chain} | deployer {acct.address} | balance {Web3.from_wei(w3.eth.get_balance(acct.address), 'ether')} | preset {args.preset}")
    if args.start_in is not None and args.start_at is not None:
        sys.exit("pass --start-in or --start-at, not both")
    now = w3.eth.get_block("latest")["timestamp"]
    start = args.start_at if args.start_at is not None else (None if args.start_in is None else now + args.start_in)
    if start is not None and start <= now + 600:
        sys.exit("refusing: the start time must be at least 10 minutes after the latest block")
    try:
        rec = deploy_system(w3, acct, args.preset, args.treasury_owner, start, args.launch)
    except core.DeployRefused as exc:
        sys.exit(f"refusing: {exc}")
    rec["marketOpensAt"] = int(rec["genesis"]) + args.market_delay_days * 86400
    out.write_text(json.dumps(rec, indent=2) + "\n")
    print(json.dumps({k: rec[k] for k in ("ProofMining", "ProofToken", "MiningLots", "Treasury", "ProofMarket", "LotMarket", "genesis")}, indent=2))
    print(f"-> {out}")


if __name__ == "__main__":
    main()
