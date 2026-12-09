"""Full-system launch rehearsal on a local fork of BNB Smart Chain mainnet (GO_LIVE A11).

    anvil --fork-url https://bsc-rpc.publicnode.com --port 8665
    python tools/launch_rehearsal.py --rpc http://127.0.0.1:8665 --treasury-owner 0x...

Deploys the exact `mainnet-launch` preset with the launch deployer key (signed locally, sent only to the fork),
then exercises the whole lifecycle against real mainnet state (BLAKE2b precompile, real USDT):
deploy -> parameter checks -> start delay -> GPU mining -> claims -> lots (issue, redeem, withdraw) ->
PROOF order book trade -> lot sale -> treasury fee payout through the timelock -> indexer/API -> independent audit.
Writes deployments/56-launch-rehearsal.json. Refuses to run against anything but a local fork of chain 56.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from eth_account import Account
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools"), str(ROOT / "miner")]
import deploy_system  # noqa: E402
from indexer.api import Api  # noqa: E402
from indexer.indexer import Indexer  # noqa: E402
from proofminer.keyenv import load_key  # noqa: E402

USDT = "0x55d398326f99059fF775485246999027B3197955"
USDT_WHALE = "0xF977814e90dA44bFA03b6295A0616a897441aceC"  # Binance hot wallet; impersonated on the fork only
ABI = lambda n: json.loads((ROOT / f"miner/proofminer/abi/{n}.json").read_text())
ERC20 = [{"name": n, "type": "function", "stateMutability": m, "inputs": i, "outputs": o} for n, m, i, o in (
    ("balanceOf", "view", [{"type": "address"}], [{"type": "uint256"}]),
    ("approve", "nonpayable", [{"type": "address"}, {"type": "uint256"}], [{"type": "bool"}]),
    ("transfer", "nonpayable", [{"type": "address"}, {"type": "uint256"}], [{"type": "bool"}]),
    ("allowance", "view", [{"type": "address"}, {"type": "address"}], [{"type": "uint256"}]))]

report: dict = {"checks": [], "tx": []}


def check(name: str, ok: bool, detail="") -> None:
    report["checks"].append({"check": name, "ok": bool(ok), "detail": str(detail)})
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail != "" else ""), flush=True)
    if not ok:
        raise SystemExit(f"rehearsal failed at: {name}")


def send(w3, acct, fn, label, gas=3_000_000):
    tx = fn.build_transaction({"from": acct.address, "nonce": w3.eth.get_transaction_count(acct.address), "gas": gas,
                               "gasPrice": w3.eth.gas_price, "chainId": w3.eth.chain_id})
    h = w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction)
    for _ in range(60):  # a fork answers an early receipt lookup with an upstream error; retry
        try:
            rc = w3.eth.wait_for_transaction_receipt(h, timeout=30)
            break
        except Exception:
            time.sleep(1)
    report["tx"].append({"label": label, "tx": rc["transactionHash"].hex(), "gas": rc["gasUsed"], "status": rc["status"]})
    if rc["status"] != 1:
        raise SystemExit(f"transaction failed: {label}")
    return rc


def warp(w3, seconds: int) -> None:
    w3.provider.make_request("evm_increaseTime", [seconds])
    w3.provider.make_request("evm_mine", [])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rpc", default="http://127.0.0.1:8665")
    ap.add_argument("--treasury-owner", required=True)
    ap.add_argument("--mine-seconds", type=int, default=240)
    ap.add_argument("--backend", default="cuda")
    ap.add_argument("--name", default="56-launch-rehearsal", help="output file prefix under deployments/")
    a = ap.parse_args()

    w3 = Web3(Web3.HTTPProvider(a.rpc, request_kwargs={"timeout": 120}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)  # BSC headers carry long extraData
    if w3.eth.chain_id != 56 or not (w3.client_version or "").lower().startswith("anvil"):
        raise SystemExit("refusing: --rpc must be a local anvil fork of BSC mainnet (chain 56)")
    # anvil caches whatever is touched now; the upstream prunes old state within minutes
    w3.eth.call({"to": "0x0000000000000000000000000000000000000009", "data": "0x" + "00" * 213})
    usdt = w3.eth.contract(USDT, abi=ERC20)
    usdt.functions.balanceOf(USDT_WHALE).call()

    key = load_key("PROOFMINT_DEPLOYER_KEY")
    if not key:
        raise SystemExit("PROOFMINT_DEPLOYER_KEY not found in the environment or .env")
    dep = Account.from_key(key)
    # A fresh throwaway buyer: well-known dev-key addresses carry EIP-7702 sweeper delegations on BSC mainnet,
    # which turns them into contracts that reject ERC-721 transfers.
    buyer = Account.create()
    owner = Web3.to_checksum_address(a.treasury_owner)
    report.update({"forkBlock": w3.eth.block_number, "deployer": dep.address, "treasuryOwner": owner, "startedAt": time.time()})
    nonce0 = w3.eth.get_transaction_count(dep.address)

    # 1. deploy exactly what the launch will deploy
    rec = deploy_system.deploy_system(w3, dep, "mainnet-launch", owner, launch=True)
    report["deployment"] = {k: rec[k] for k in ("ProofMining", "ProofToken", "MiningLots", "Treasury", "ProofMarket", "LotMarket", "genesis", "block")}
    report["deployment"]["deployerNonceAtStart"] = nonce0
    c = {k: w3.eth.contract(rec[k], abi=ABI(k)) for k in ("ProofMining", "ProofToken", "MiningLots", "Treasury", "ProofMarket", "LotMarket")}
    m, tok, lots, tre, mk, lm = (c[k].functions for k in ("ProofMining", "ProofToken", "MiningLots", "Treasury", "ProofMarket", "LotMarket"))
    now = w3.eth.get_block("latest")["timestamp"]
    # The upstream is not an archive node and BSC state ages out within minutes: read every mainnet storage
    # slot the rehearsal will touch now (anvil caches it), then mine local blocks so that reads of recent
    # blocks ("latest - k", finalized) never reach back before the fork point.
    for who in (rec["Treasury"], rec["ProofMarket"], rec["LotMarket"], owner, buyer.address, USDT_WHALE):
        usdt.functions.balanceOf(who).call()
    for spender in (rec["ProofMarket"], rec["LotMarket"]):
        usdt.functions.allowance(buyer.address, spender).call()
    w3.eth.get_balance(buyer.address)
    w3.provider.make_request("anvil_mine", [300])

    # 2. parameters
    check("cap 21,000,000 PROOF", tok.cap().call() == 21_000_000 * 10**18)
    check("name/symbol ProofMint/PROOF", (tok.name().call(), tok.symbol().call()) == ("ProofMint", "PROOF"))
    check("token minter is ProofMining", tok.minter().call() == rec["ProofMining"])
    check("1 h epochs, 10 min grace", (m.epochLength().call(), m.submissionGrace().call()) == (3600, 600))
    check("participation tiers: 500 / 2,000 from 4.5 GH/s / 20,000 from 45 GH/s, no halving, 21M max supply",
          m.initialEpochReward().call() == 500 * 10**18 and m.tiers().call() == [[4_500_000_000, 45_000_000_000], [2_000 * 10**18, 20_000 * 10**18]]
          and m.halvingInterval().call() == 2**64 - 1 and m.maxSupply().call() == 21_000_000 * 10**18)
    check("mining starts 48 h after deployment", abs(m.genesis().call() - (now + 48 * 3600)) <= 120, m.genesis().call() - now)
    check("table size 2^26", m.tableSize().call() == 1 << 26)
    check("lot size 10 PROOF, lots wired to ProofMining", lots.lotSize().call() == 10 * 10**18 and lots.mining().call() == rec["ProofMining"])
    check("treasury owner and 48 h timelock", (tre.owner().call(), tre.delay().call()) == (owner, 48 * 3600))
    check("2% mining fee to the treasury wallet", (m.feeBps().call(), m.feeRecipient().call()) == (200, owner))
    check("markets pay fees to the treasury, 0.5% taker fee",
          mk.feeRecipient().call() == lm.feeRecipient().call() == rec["Treasury"] and mk.takerFeeBps().call() == lm.takerFeeBps().call() == 50)
    check("quote tokens are mainnet USDT, USDC, WBNB", sorted(mk.quoteTokens().call()) == sorted(Web3.to_checksum_address(x) for x in deploy_system.QUOTES[56].values()))
    check("nothing minted before start", tok.totalSupply().call() == 0)
    try:
        m.openEpoch().call({"from": dep.address})
        early = False
    except Exception:
        early = True
    check("epochs cannot open before the start time", early)

    # 3. start delay passes; real GPU mining against the forked mainnet state
    warp(w3, 48 * 3600 + 5)
    send(w3, dep, m.openEpoch(), "openEpoch")
    env = dict(os.environ, PYTHONPATH=f"{ROOT}{os.pathsep}{ROOT / 'miner'}", PROOFMINT_SUBMITTER_KEY=key)
    py = str(ROOT / ".venv-cuda/Scripts/python.exe") if a.backend == "cuda" else sys.executable
    log = ROOT / f"deployments/{a.name}-miner.log"
    with log.open("w") as fh:
        subprocess.run([py, "-W", "ignore", "-u", "-m", "proofminer", "--backend", a.backend, "mine", "--rpc", a.rpc,
                        "--contract", rec["ProofMining"], "--beneficiary", f"{owner},{buyer.address}", "--block-tag", "latest", "--submissions-per-epoch", "60",
                        "--duration", str(a.mine_seconds), "--status-every", "60"], cwd=ROOT, env=env, stdout=fh, stderr=subprocess.STDOUT, check=False)
    lines = log.read_text(errors="replace").splitlines()
    accepted = sum(" accepted  epoch " in line for line in lines)
    report["minerRejected"] = sum(" REJECTED " in line for line in lines)
    proofs = m.proofCount().call()
    check("GPU proofs accepted on-chain (BSC precompile on forked mainnet)", proofs > 0 and proofs == accepted and report["minerRejected"] == 0,
          f"{proofs} proofs, {report['minerRejected']} rejected")
    report["proofs"] = proofs

    # 4. claims after the epoch and its grace window
    warp(w3, 3600 + 600 + 5)
    for who in (owner, buyer.address):
        if m.workOf(0, who).call() > 0:
            send(w3, dep, m.claimMany([0], who), f"claim {who[:8]}")
    supply = tok.totalSupply().call()
    fee_paid = tok.balanceOf(owner).call()  # before any withdrawal, the owner's PROOF is exactly the fee
    check("first epoch opened at the base tier (no hashrate measured yet)", m.epochState(0).call()[4] == 500 * 10**18)
    check("claims mint the epoch reward: 98% to miners (lots), 2% fee to the treasury wallet",
          499 * 10**18 < supply <= 500 * 10**18 and supply == tok.balanceOf(rec["MiningLots"]).call() + fee_paid
          and abs(fee_paid - supply * 2 // 100) <= 2, f"supply {supply / 1e18}, fee {fee_paid / 1e18}")

    # 5. lots: issue, redeem, withdraw (owner == deployer here; the deployer key controls the owner's lots)
    if owner == dep.address and lots.progress(owner).call() >= 30 * 10**18:
        send(w3, dep, lots.issueLots(3), "issueLots(3)")
        check("3 lots issued", lots.balanceOf(owner).call() == 3)
        bal = tok.balanceOf(owner).call()
        send(w3, dep, lots.redeem(1), "redeem lot 1")
        check("redeemed lot pays exactly 10 PROOF", tok.balanceOf(owner).call() == bal + 10 * 10**18 and lots.isRedeemed(1).call())
        send(w3, dep, lots.withdraw(5 * 10**18, owner), "withdraw 5 PROOF")
        check("remainder withdrawable as PROOF", tok.balanceOf(owner).call() == bal + 15 * 10**18)

        # 6. PROOF order book with real USDT: owner asks 2 PROOF at 0.5 USDT, buyer takes 1
        w3.provider.make_request("anvil_setBalance", [buyer.address, hex(10**18)])
        w3.provider.make_request("anvil_impersonateAccount", [USDT_WHALE])
        w3.provider.make_request("anvil_setBalance", [USDT_WHALE, hex(10**18)])
        w3.eth.wait_for_transaction_receipt(usdt.functions.transfer(buyer.address, 100 * 10**18).transact({"from": USDT_WHALE}))
        w3.provider.make_request("anvil_stopImpersonatingAccount", [USDT_WHALE])
        send(w3, dep, tok.approve(rec["ProofMarket"], 2 * 10**18), "approve PROOF")
        send(w3, dep, mk.placeSell(USDT, 5 * 10**17, 2 * 10**18, 0), "placeSell")
        oid = mk.nextOrderId().call() - 1
        send(w3, buyer, usdt.functions.approve(rec["ProofMarket"], 10**20), "approve USDT")
        u0 = usdt.functions.balanceOf(owner).call()
        send(w3, buyer, mk.buy(USDT, [oid], [10**18], 10**18, 2**40), "buy 1 PROOF")
        check("order book trade settles in real USDT, 0.5% fee to treasury",
              tok.balanceOf(buyer.address).call() >= 10**18 and usdt.functions.balanceOf(owner).call() == u0 + 5 * 10**17
              and usdt.functions.balanceOf(rec["Treasury"]).call() == 25 * 10**14)

        # 7. lot market: owner lists lot 2 for 4 USDT, buyer buys it
        send(w3, dep, lots.approve(rec["LotMarket"], 2), "approve lot 2")
        send(w3, dep, lm.list(2, USDT, 4 * 10**18, 0), "list lot 2")
        send(w3, buyer, usdt.functions.approve(rec["LotMarket"], 10**20), "approve USDT (lots)")
        send(w3, buyer, lm.buyListing(2, 5 * 10**18, 2**40), "buy lot 2")
        check("lot sale settles; fee to treasury", lots.ownerOf(2).call() == buyer.address
              and usdt.functions.balanceOf(rec["Treasury"]).call() == 25 * 10**14 + 2 * 10**16)
        bal = tok.balanceOf(buyer.address).call()
        send(w3, buyer, lots.redeem(2), "buyer redeems lot 2")
        check("bought lot redeems for 10 PROOF", tok.balanceOf(buyer.address).call() == bal + 10 * 10**18)

        # 8. treasury: assign the fees, propose a payout, timelock, execute
        fees = usdt.functions.balanceOf(rec["Treasury"]).call()
        send(w3, dep, tre.assign(1, USDT, fees), "treasury assign")
        send(w3, dep, tre.propose(1, USDT, owner, fees, "rehearsal payout"), "treasury propose")
        pid = tre.proposalCount().call() - 1
        try:
            tre.execute(pid).call({"from": buyer.address})
            early = False
        except Exception:
            early = True
        check("treasury payout blocked before the 48 h timelock", early)
        warp(w3, 48 * 3600 + 5)
        u0 = usdt.functions.balanceOf(owner).call()
        send(w3, buyer, tre.execute(pid), "treasury execute")
        check("treasury payout executes after the timelock", usdt.functions.balanceOf(owner).call() == u0 + fees)
    else:
        check("treasury owner is the deployer (lot and market steps need its key)", False, "owner differs from deployer")

    # 9. indexer + API over the fork, then the independent audit
    w3.provider.make_request("anvil_mine", [80])
    db = str(Path(tempfile.mkdtemp()) / "rehearsal.db")
    sysrec = {**rec, "quotes": deploy_system.QUOTES[56]}
    idx = Indexer(a.rpc, sysrec, db, [], 5000, 0)
    while idx.sync_once():
        pass
    api = Api(a.rpc, sysrec, db)
    net = api.network()
    check("API matches chain: proofs and supply", net["proofCount"] == proofs and net["totalSupply"] == str(tok.totalSupply().call()))
    check("API lot state: redeemed lots gone, remaining lot owned", api.lots_owned(buyer.address)["lots"] == []
          and api.lots_owned(owner)["lots"] == [3] and api.lot(2)["redeemed"] and api.lot(1)["redeemed"])
    mv = api.market_view()
    check("API market view: open order and trades", len(mv["trades"]) == 1 and len(mv["orders"]) == 1 and len(mv["lotSales"]) == 1)
    dep_file = ROOT / f"deployments/{a.name}-deployment.json"
    dep_file.write_text(json.dumps(rec, indent=2, default=str))
    audit = subprocess.run([sys.executable, "-m", "reference.audit", "--rpc", a.rpc, "--contract", rec["ProofMining"],
                            "--deployment", str(dep_file)], cwd=ROOT, capture_output=True, text=True)
    tail = (audit.stdout + audit.stderr).strip().splitlines()[-3:]
    report["audit"] = tail
    check("independent audit passes", audit.returncode == 0, " | ".join(tail))

    report["finishedAt"] = time.time()
    report["gasTotal"] = sum(t["gas"] for t in report["tx"])
    (ROOT / f"deployments/{a.name}.json").write_text(json.dumps(report, indent=2, default=str))
    print(f"\nREHEARSAL PASSED: {len(report['checks'])} checks, {proofs} GPU proofs; deployment addresses on the fork:")
    print(json.dumps(report["deployment"], indent=2))


if __name__ == "__main__":
    main()
