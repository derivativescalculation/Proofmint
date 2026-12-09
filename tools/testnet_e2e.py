"""Step 2 end-to-end orchestration on BNB Smart Chain: mainnet test run (chain 56) or testnet (chain 97).

    python tools/testnet_e2e.py --network mainnet preflight   # all pre-deployment gates, deploys nothing
    python tools/testnet_e2e.py --network mainnet deploy      # gates, then deployment A (+ replay target B)
    python tools/testnet_e2e.py --network mainnet replay      # withheld proof: cross-chain, cross-deployment, duplicate
    python tools/testnet_e2e.py --network mainnet verify      # independent reward/balance check + gas comparison

On mainnet the "mainnet-test" preset deploys a worthless, clearly labelled test token
("ProofMint Test" / tPROOF, cap 2 tPROOF). It is not the $PROOF launch.

Keys come only from the environment or the git-ignored .env file and are never printed. Every
transaction hash is appended to deployments/97-tx.jsonl. Each step stops with the exact failure; nothing
is bypassed.
"""
from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

from eth_account import Account
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "miner"))
sys.path.insert(0, str(ROOT / "tools"))

import deploy as deploy_tool  # noqa: E402
from proofminer.keyenv import load_key  # noqa: E402
from reference.protocol import check, job_header, target  # noqa: E402

NETWORKS = {
    "mainnet": dict(chain_id=56, genesis="0x0d21840abff46b96c84b2ac9e10e4f5cdaeb5693cb665db62a2f3b02d2d57b5b",
                    rpc="https://bsc-dataseed.bnbchain.org", rpc_logs="https://bsc-mainnet.gateway.tatum.io,https://1rpc.io/bnb", log_step=25,
                    fork_rpc="https://bsc-dataseed.bnbchain.org", preset="mainnet-test", min_balance=Web3.to_wei(0.004, "ether"), expected_symbol="tPROOF"),
    "testnet": dict(chain_id=97, genesis="0x6d3c66c5357ec91d5c43af47e234a939b22557cbb552dc45bebbceeed90fbe34",
                    rpc="https://data-seed-prebsc-1-s1.bnbchain.org:8545", rpc_logs="https://bsc-testnet-rpc.publicnode.com",
                    log_step=2000, fork_rpc="https://bsc-testnet-rpc.publicnode.com", preset="testnet-e2e", min_balance=Web3.to_wei(0.01, "ether"), expected_symbol="PROOF"),
}
ABI = ROOT / "miner/proofminer/abi"
ZERO_ADDR = "0x0000000000000000000000000000000000000000"
CHAIN_ID = GENESIS_HASH = RPC = RPC_LOGS = PRESET = MIN_BALANCE = EXPECTED_SYMBOL = None
DEP_A = DEP_B = TXLOG = RESULTS = None
DEPLOYED_COMMIT = None
LOG_STEP = FORK_RPC = None
# Anvil's public development key signs on local forks, so no mainnet-valid signature is ever created there.
FORK_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"


def select_network(name: str) -> None:
    global CHAIN_ID, GENESIS_HASH, RPC, RPC_LOGS, PRESET, MIN_BALANCE, EXPECTED_SYMBOL, DEP_A, DEP_B, TXLOG, RESULTS, DEPLOYED_COMMIT
    global LOG_STEP, FORK_RPC
    n = NETWORKS[name]
    LOG_STEP, FORK_RPC = n["log_step"], n["fork_rpc"]
    CHAIN_ID, GENESIS_HASH, RPC, RPC_LOGS = n["chain_id"], n["genesis"], n["rpc"], n["rpc_logs"]
    PRESET, MIN_BALANCE, EXPECTED_SYMBOL = n["preset"], n["min_balance"], n["expected_symbol"]
    DEP_A = ROOT / f"deployments/{CHAIN_ID}.json"
    DEP_B = ROOT / f"deployments/{CHAIN_ID}-replay-target.json"
    TXLOG = ROOT / f"deployments/{CHAIN_ID}-tx.jsonl"
    RESULTS = ROOT / f"deployments/{CHAIN_ID}-results.json"
    # The commit that last changed the deployable contracts; deployment is refused if the tree differs.
    DEPLOYED_COMMIT = git("log", "-1", "--format=%h", "--", "contracts/src", "contracts/foundry.toml")


class Stop(Exception):
    pass


def gate(cond: bool, ok: str, fail: str) -> None:
    if not cond:
        raise Stop(fail)
    print(f"  [ok] {ok}")


def txlog(**rec) -> None:
    rec["time"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(TXLOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")


def h(x) -> str:
    return "0x" + bytes(x).hex().removeprefix("0x")


def account():
    key = load_key("PROOFMINT_DEPLOYER_KEY")
    if not key:
        raise Stop("PROOFMINT_DEPLOYER_KEY not found in the environment or .env")
    acct = Account.from_key(key)
    del key
    return acct


def w3_for(url: str) -> Web3:
    w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 60}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)  # BSC extraData > 32 bytes
    return w3


def git(*args) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


# ------------------------------------------------------------------------------------------------- gates
def preflight(require_funds: bool = True) -> tuple[Web3, object]:
    print("pre-deployment gates")
    status = git("status", "--porcelain", "--", "contracts")
    gate(status == "", "contracts/ has no uncommitted changes", f"contracts/ has uncommitted changes:\n{status}")
    diff = git("diff", "--name-only", DEPLOYED_COMMIT, "--", "contracts/src", "contracts/foundry.toml")
    gate(diff == "", f"contracts/src and foundry.toml are identical to {DEPLOYED_COMMIT}",
         f"contract sources differ from {DEPLOYED_COMMIT}: {diff}")
    gate(PRESET in deploy_tool.PRESETS and deploy_tool.PRESETS[PRESET].get("tokenSymbol", "PROOF") == EXPECTED_SYMBOL,
         f"preset '{PRESET}' deploys symbol {EXPECTED_SYMBOL}", f"preset '{PRESET}' does not deploy {EXPECTED_SYMBOL}")
    gate(subprocess.run(["git", "check-ignore", "-q", ".env"], cwd=ROOT).returncode == 0, ".env is git-ignored",
         ".env is NOT git-ignored")
    tracked = git("ls-files", ".env")
    gate(tracked == "", ".env is not tracked", ".env is tracked by git")

    build = subprocess.run(["forge", "build"], cwd=ROOT / "contracts", capture_output=True, text=True)
    gate(build.returncode == 0, "forge build succeeded", f"forge build failed:\n{build.stdout}\n{build.stderr}")

    acct = account()
    seen = []
    for url in (RPC, *RPC_LOGS.split(",")):
        w3 = w3_for(url)
        cid = w3.eth.chain_id
        gen = h(w3.eth.get_block(0)["hash"])
        gate(cid == CHAIN_ID and gen == GENESIS_HASH, f"{url}: chain id {CHAIN_ID}, expected genesis {GENESIS_HASH[:12]}..",
             f"{url}: chain id {cid}, genesis {gen} - not the expected BNB Smart Chain network")
        seen.append(w3)
    fin = seen[0].eth.get_block("finalized")["number"] - 5
    gate(h(seen[0].eth.get_block(fin)["hash"]) == h(seen[1].eth.get_block(fin)["hash"]),
         f"both endpoints agree on block {fin}", "endpoints disagree on a finalized block hash")
    bal = seen[0].eth.get_balance(acct.address)
    print(f"  [..] deployer {acct.address} balance {Web3.from_wei(bal, 'ether')} BNB on chain {CHAIN_ID}")
    if require_funds:
        gate(bal >= MIN_BALANCE, "deployer funded",
             f"deployer has {Web3.from_wei(bal, 'ether')} BNB, need >= {Web3.from_wei(MIN_BALANCE, 'ether')}")
    return seen[0], acct


# ------------------------------------------------------------------------------------------------- bytecode
def verify_bytecode(w3: Web3, address: str, name: str) -> None:
    art = json.loads((ROOT / f"contracts/out/{name}.sol/{name}.json").read_text())
    expected = bytearray(bytes.fromhex(art["deployedBytecode"]["object"].removeprefix("0x")))
    onchain = bytearray(w3.eth.get_code(address))
    gate(len(onchain) == len(expected), f"{name} runtime size matches the build ({len(expected)} bytes)",
         f"{name} at {address}: runtime size {len(onchain)} != build {len(expected)}")
    for refs in art["deployedBytecode"].get("immutableReferences", {}).values():
        for r in refs:
            expected[r["start"]:r["start"] + r["length"]] = b"\0" * r["length"]
            onchain[r["start"]:r["start"] + r["length"]] = b"\0" * r["length"]
    gate(onchain == expected, f"{name} runtime bytecode equals the {DEPLOYED_COMMIT} build (immutables masked)",
         f"{name} at {address}: runtime bytecode differs from the local build")


# ------------------------------------------------------------------------------------------------- deploy
def cmd_deploy(args) -> None:
    w3, acct = preflight()
    if DEP_A.exists() and not args.force:
        raise Stop(f"{DEP_A} already exists; refusing to redeploy (use --force)")
    start = w3.eth.get_block("latest")["timestamp"] + args.start_in
    commit = git("rev-parse", "HEAD")
    out = {}
    for label, path in (("A", DEP_A), ("B", DEP_B)):
        rec = deploy_tool.deploy(w3, acct, PRESET, start, max_cost_wei=Web3.to_wei(0.002, "ether"))
        rec.update(gitHead=commit, contractsCommit=DEPLOYED_COMMIT,
                   role="primary deployment" if label == "A" else "replay-target deployment (identical config, used only to prove proofs cannot be replayed across deployments)")
        path.write_text(json.dumps(rec, indent=2) + "\n")
        txlog(kind=f"deploy-{label}", tx=rec["txHash"], block=rec["block"], gasUsed=rec["gasUsed"],
              ProofMining=rec["ProofMining"], ProofToken=rec["ProofToken"])
        print(f"  deployment {label}: ProofMining {rec['ProofMining']} ProofToken {rec['ProofToken']} tx {rec['txHash']} gas {rec['gasUsed']:,}")
        out[label] = rec
    time.sleep(3)
    for label, rec in out.items():
        verify_bytecode(w3, rec["ProofMining"], "ProofMining")
        verify_bytecode(w3, rec["ProofToken"], "ProofToken")
    a, b = out["A"], out["B"]
    gate(a["genesis"] == b["genesis"] == start, f"A and B share startTime {start} (aligned epoch numbers)",
         "A and B start times differ")
    print(f"mining starts at {time.strftime('%H:%M:%S', time.localtime(start))}")


# ------------------------------------------------------------------------------------------------- replay
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _send(w3, acct, fn, gas, kind, **extra):
    tx = fn.build_transaction({"from": acct.address, "nonce": w3.eth.get_transaction_count(acct.address, "pending"),
                               "gas": gas, "gasPrice": w3.eth.gas_price, "chainId": w3.eth.chain_id})
    txh = w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction)
    rc = w3.eth.wait_for_transaction_receipt(txh, timeout=180)
    rec = dict(kind=kind, tx=h(txh), block=rc["blockNumber"], gasUsed=rc["gasUsed"], status=rc["status"], **extra)
    return rec


def _revert_reason(w3, contract, fn_name, args, sender) -> str:
    try:
        getattr(contract.functions, fn_name)(*args).call({"from": sender})
        return "no revert"
    except Exception as exc:
        msg = str(exc)
        errs = {e["name"]: Web3.keccak(text=e["name"] + "(" + ",".join(i["type"] for i in e["inputs"]) + ")")[:4].hex()
                for e in contract.abi if e["type"] == "error"}
        for name, sel in errs.items():
            if sel.removeprefix("0x") in msg:
                return name
        return msg[:120]


def at_finalized(w3: Web3, fn):
    """Read at the finalized block by NUMBER (public BSC seeds reject the literal tag), retrying slightly
    earlier blocks if a load-balanced backend lacks it."""
    n = min(w3.eth.get_block("finalized")["number"], w3.eth.block_number)
    for back in (0, 2, 4):
        try:
            return fn.call(block_identifier=n - back)
        except Exception as exc:
            last = exc
    raise last


def warm_fork(fw: Web3) -> None:
    """A fork of a non-archive node can only load state for ~a minute before the upstream prunes it
    ("missing trie node"). Touch every account the flow needs (the BLAKE2b precompile 0x09) right away
    so anvil caches it."""
    fw.eth.call({"to": "0x0000000000000000000000000000000000000009", "data": "0x" + "00" * 213})


def cmd_replay(args) -> None:
    w3, acct = preflight()
    a, b = json.loads(DEP_A.read_text()), json.loads(DEP_B.read_text())
    abi = json.loads((ABI / "ProofMining.json").read_text())
    mA, mB = w3.eth.contract(a["ProofMining"], abi=abi), w3.eth.contract(b["ProofMining"], abi=abi)
    beneficiary = Web3.to_checksum_address(load_key("PROOFMINT_BENEFICIARY_A") or acct.address)
    results = {"beneficiary": beneficiary}

    # Make sure the current epoch is open on both deployments and finalized.
    epoch = mA.functions.currentEpoch().call()
    for label, m in (("A", mA), ("B", mB)):
        if not m.functions.started().call() or m.functions.lastOpenedEpoch().call() < epoch:
            rec = _send(w3, acct, m.functions.openEpoch(), 200_000, f"openEpoch-{label}", epoch=epoch)
            txlog(**rec)
    for _ in range(60):
        if all(at_finalized(w3, m.functions.lastOpenedEpoch()) == epoch for m in (mA, mB)):
            break
        time.sleep(1)
    gate(mB.functions.lastOpenedEpoch().call() == epoch == mA.functions.lastOpenedEpoch().call(),
         f"epoch {epoch} open on A and B", "could not open the same epoch on both deployments")
    challenge, min_diff = at_finalized(w3, mA.functions.epochState(epoch))[:2]
    header = job_header(CHAIN_ID, a["ProofMining"], epoch, challenge, beneficiary, 0, min_diff)
    gate(header == mA.functions.jobHeader(epoch, beneficiary, 0, min_diff).call(), "job header matches the contract",
         "local job header differs from contract")

    # Mine one proof on the GPU and withhold it.
    from proofminer import preflight as pf
    from proofminer.engine import GpuEngine, list_devices
    dev = list_devices()[0]
    mem = pf.check(a and int(a["config"]["tableSize"]), dev.name)
    print(mem.report())
    if not mem.ok:
        raise Stop("memory pre-flight failed; not mining")
    d = min_diff
    with GpuEngine(dev, int(a["config"]["tableSize"])) as eng:
        eng.build_table(epoch, log=print)
        eng.autotune()
        nonce, found = int.from_bytes(bytes.fromhex(challenge.hex()[-12:]), "big") << 8, None
        while found is None:
            r = eng.search(header, target(d), nonce)
            nonce += r.hashes
            found = r.nonces[0] if r.nonces else None
    ok, hit = check(header, found, epoch, int(a["config"]["tableSize"]), d)
    gate(ok, f"GPU proof found and CPU-verified: epoch {epoch} nonce {found:#x} d={d:,}", "GPU proof failed CPU re-check")
    results["proof"] = dict(epoch=epoch, nonce=str(found), difficulty=str(d), hit=hex(hit), header=h(header))
    args_ = (epoch, beneficiary, 0, found, d)

    # 1. Cross-chain replay on local forks of BSC testnet: identical state, only the chain id differs.
    if not shutil.which("anvil"):
        raise Stop("anvil not found (needed for the fork experiment)")
    fork = {}
    for cid in (CHAIN_ID, 31337):
        port = _free_port()
        proc = subprocess.Popen(["anvil", "--fork-url", FORK_RPC, "--chain-id", str(cid), "--port", str(port), "--silent"])
        try:
            fw = w3_for(f"http://127.0.0.1:{port}")
            for _ in range(200):
                if fw.is_connected():
                    break
                time.sleep(0.2)
            warm_fork(fw)
            fm = fw.eth.contract(a["ProofMining"], abi=abi)
            fork_acct = Account.from_key(FORK_KEY)  # funded by anvil on forks; never the real key
            reason = _revert_reason(fw, fm, "submit", args_, fork_acct.address)
            rec = _send(fw, fork_acct, fm.functions.submit(*args_), 1_500_000, f"fork-{cid}-submit")
            fork[cid] = dict(simulated=reason, status=rec["status"], gasUsed=rec["gasUsed"])
        finally:
            proc.terminate()
    results["crossChain"] = fork
    gate(fork[CHAIN_ID]["status"] == 1, f"control: on a chain-id-{CHAIN_ID} fork the proof is accepted",
         f"control fork rejected the proof: {fork[CHAIN_ID]}")
    gate(fork[31337]["status"] == 0 and fork[31337]["simulated"] == "InsufficientWork",
         "cross-chain replay: on a chain-id-31337 fork of the same state the proof is rejected (InsufficientWork)",
         f"cross-chain replay was not rejected as expected: {fork[31337]}")

    # 2. Cross-deployment replay on the real testnet: same epoch number, beneficiary, nonce, difficulty.
    reason = _revert_reason(w3, mB, "submit", args_, acct.address)
    rec = _send(w3, acct, mB.functions.submit(*args_), 1_500_000, "replay-to-B", expectedRevert=reason)
    txlog(**rec)
    results["crossDeployment"] = rec | {"reason": reason}
    gate(rec["status"] == 0 and reason == "InsufficientWork",
         f"cross-deployment replay rejected on chain {CHAIN_ID} ({reason}), tx {rec['tx']}", f"replay to B not rejected: {rec} {reason}")

    # 3. Genuine submission to A, then a duplicate.
    rec = _send(w3, acct, mA.functions.submit(*args_), 1_500_000, "submit-withheld-A")
    txlog(**rec)
    gate(rec["status"] == 1, f"withheld proof accepted on A, tx {rec['tx']} gas {rec['gasUsed']:,}", f"A rejected the proof: {rec}")
    results["accepted"] = rec
    reason = _revert_reason(w3, mA, "submit", args_, acct.address)
    rec = _send(w3, acct, mA.functions.submit(*args_), 1_500_000, "duplicate-to-A", expectedRevert=reason)
    txlog(**rec)
    results["duplicate"] = rec | {"reason": reason}
    gate(rec["status"] == 0 and reason == "DuplicateSolution",
         f"duplicate rejected on chain {CHAIN_ID} (DuplicateSolution), gas {rec['gasUsed']:,}, tx {rec['tx']}", f"duplicate not rejected: {rec}")
    # Same nonce at a lower declared difficulty is the same proof.
    if d > 1:
        reason = _revert_reason(w3, mA, "submit", (epoch, beneficiary, 0, found, max(min_diff, 1)), acct.address)
        results["duplicateLowerDifficulty"] = reason
    RESULTS.write_text(json.dumps(results, indent=2, default=str) + "\n")
    print(f"replay experiment complete -> {RESULTS}")


# ------------------------------------------------------------------------------------------------- verify
LOCAL_GAS = {"submit (first in epoch)": (1_089_533, 1_123_733), "submit (repeat)": (1_038_233, 1_055_345),
             "openEpoch": (99_872, 106_524), "claimMany": (118_417, 135_517), "deploy": (2_913_259, 2_913_259)}


def cmd_verify(args) -> None:
    from reference.audit import Report, check_completeness, events_from_receipts
    w3 = w3_for(RPC)
    a = json.loads(DEP_A.read_text())
    abi = json.loads((ABI / "ProofMining.json").read_text())
    m = w3.eth.contract(a["ProofMining"], abi=abi)
    tok = w3.eth.contract(a["ProofToken"], abi=json.loads((ABI / "ProofToken.json").read_text()))
    # Public BSC endpoints cannot serve this deployment's log history (rate limits, 25-block windows,
    # "only the latest 250 blocks"), so events come from the receipts of every recorded transaction and
    # completeness is proven against on-chain counters.
    found, ntx = events_from_receipts(w3, m, tok, [TXLOG, ROOT / f"deployments/{CHAIN_ID}-proofs.jsonl"])
    proofs, claims, opened = found["ProofInscribed"], found["Claimed"], found["EpochOpened"]
    rep = Report()
    check_completeness(rep, m, tok, opened, proofs, claims, [t for t in found["Transfer"] if t.args["from"] == ZERO_ADDR])
    gate(not rep.errors, f"event set complete ({ntx} receipts; proofCount, epochs and supply match)", f"incomplete events: {rep.errors}")
    work, total = defaultdict(int), defaultdict(int)
    for p in proofs:
        tip = p.args.difficulty * p.args.tipBps // 10_000
        work[(p.args.epoch, p.args.beneficiary)] += p.args.difficulty - tip
        work[(p.args.epoch, p.args.submitter)] += tip
        total[p.args.epoch] += p.args.difficulty
    R, H = int(a["config"]["initialEpochReward"]), int(a["config"]["halvingInterval"])
    sym = tok.functions.symbol().call()
    expected, report = defaultdict(int), {"epochs": {}, "accounts": {}}
    for c in claims:
        e, acct = c.args.epoch, c.args.account
        exp = (R >> (e // H)) * work[(e, acct)] // total[e]
        gate(exp == c.args.amount, f"claim epoch {e} {acct[:10]}..: {Web3.from_wei(exp, 'ether')} {sym} as computed",
             f"claim epoch {e} {acct}: paid {c.args.amount}, independent computation {exp}")
        expected[acct] += exp
    for e in sorted(total):
        report["epochs"][e] = {"proofs": sum(1 for p in proofs if p.args.epoch == e), "totalWork": str(total[e]),
                               "difficulties": sorted({str(p.args.difficulty) for p in proofs if p.args.epoch == e})}
    for acct, exp in expected.items():
        bal = tok.functions.balanceOf(acct).call()
        gate(bal == exp, f"{acct} balance {Web3.from_wei(bal, 'ether')} {sym} equals sum of its computed rewards",
             f"{acct}: balance {bal} != computed {exp}")
        report["accounts"][acct] = str(bal)
    gate(tok.functions.totalSupply().call() == sum(expected.values()), "total supply equals the sum of all claims",
         "total supply differs from claims")

    # Gas comparison from receipts of every logged transaction.
    gas = defaultdict(list)
    first_seen = set()
    for p in sorted(proofs, key=lambda x: (x.blockNumber, x.logIndex)):
        rc = w3.eth.get_transaction_receipt(p.transactionHash)
        key = (p.args.epoch, p.args.beneficiary)
        gas["submit (first in epoch)" if key not in first_seen else "submit (repeat)"].append(rc["gasUsed"])
        first_seen.add(key)
    for ev in opened:
        gas["openEpoch"].append(w3.eth.get_transaction_receipt(ev.transactionHash)["gasUsed"])
    for c in {c.transactionHash for c in claims}:
        gas["claimMany"].append(w3.eth.get_transaction_receipt(c)["gasUsed"])
    gas["deploy"].append(a["gasUsed"])
    report["gas"] = {k: {"testnet_min": min(v), "testnet_max": max(v), "count": len(v),
                         "local_min": LOCAL_GAS[k][0], "local_max": LOCAL_GAS[k][1]} for k, v in gas.items() if v}
    for k, v in report["gas"].items():
        print(f"  gas {k:<24} chain {v['testnet_min']:>9,} - {v['testnet_max']:>9,} (n={v['count']})   "
              f"local {v['local_min']:>9,} - {v['local_max']:>9,}")
    prev = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    prev["verify"] = report
    RESULTS.write_text(json.dumps(prev, indent=2, default=str) + "\n")
    print(f"verification complete -> {RESULTS}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--network", choices=NETWORKS, default="mainnet")
    sp = p.add_subparsers(dest="cmd", required=True)
    sp.add_parser("preflight").set_defaults(fn=lambda a: preflight(require_funds=True))
    d = sp.add_parser("deploy")
    d.add_argument("--start-in", type=int, default=150)
    d.add_argument("--force", action="store_true")
    d.set_defaults(fn=cmd_deploy)
    sp.add_parser("replay").set_defaults(fn=cmd_replay)
    sp.add_parser("verify").set_defaults(fn=cmd_verify)
    args = p.parse_args()
    select_network(args.network)
    try:
        args.fn(args)
    except Stop as exc:
        print(f"STOPPED: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
