"""Read-only verification of the live deployment against its record: who created each contract, how the six
contracts point at each other, every launch parameter, the Sourcify source match, and the public site's
/api/config. Writes a JSON report and exits non-zero on any mismatch.

    python tools/verify_live.py [--system deployments/56-system.json] [--site URL] [--out deployments/56-live-verification.json]
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

ROOT = Path(__file__).resolve().parents[1]
ABI = lambda n: json.loads((ROOT / f"miner/proofminer/abi/{n}.json").read_text())
SOURCIFY = "https://sourcify.dev/server/v2/contract/{chain}/{address}"


def get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "proofmint-verify"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--system", type=Path, default=ROOT / "deployments/56-system.json")
    ap.add_argument("--rpc", default="https://bsc-dataseed.bnbchain.org")
    ap.add_argument("--site", default="https://proofmint-web-production.up.railway.app")
    ap.add_argument("--out", type=Path, default=ROOT / "deployments/56-live-verification.json")
    a = ap.parse_args()
    rec = json.loads(a.system.read_text())
    w3 = Web3(Web3.HTTPProvider(a.rpc, request_kwargs={"timeout": 30}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
    assert w3.eth.chain_id == rec["chainId"], "RPC is on the wrong chain"
    C = lambda n: w3.eth.contract(rec[n], abi=ABI(n)).functions
    checks: list[dict] = []

    def check(group: str, what: str, actual, expected):
        ok = actual == expected
        checks.append({"group": group, "check": what, "ok": ok, "actual": actual, "expected": expected})
        print(f"{'ok  ' if ok else 'FAIL'} {group:11} {what}" + ("" if ok else f": got {actual!r}, expected {expected!r}"))

    names = ["ProofMining", "ProofToken", "MiningLots", "Treasury", "ProofMarket", "LotMarket"]
    dep = rec["deployer"]

    # 1. Creation: each address has code and was created by the recorded transaction from the deployer.
    for n in names:
        check("code", f"{n} has contract code", len(w3.eth.get_code(rec[n])) > 0, True)
    r = w3.eth.get_transaction_receipt(rec["txHash"])
    t = w3.eth.get_transaction(rec["txHash"])
    check("creation", "ProofMining created by the recorded tx", r["contractAddress"], rec["ProofMining"])
    check("creation", "ProofMining tx sent by the deployer", t["from"], dep)
    for n, x in rec["systemTxs"].items():
        r = w3.eth.get_transaction_receipt(x["tx"])
        check("creation", f"{n} created by the recorded tx", r["contractAddress"], rec[n])
        check("creation", f"{n} tx sent by the deployer", w3.eth.get_transaction(x["tx"])["from"], dep)

    # 2. Wiring: how the contracts point at each other (all immutable).
    m, tok, lots, tr, mk, lm = (C(n) for n in names)
    check("wiring", "ProofMining.token = ProofToken", m.token().call(), rec["ProofToken"])
    check("wiring", "ProofToken.minter = ProofMining (only minter)", tok.minter().call(), rec["ProofMining"])
    check("wiring", "ProofMining.lots = MiningLots", m.lots().call(), rec["MiningLots"])
    check("wiring", "MiningLots.mining = ProofMining", lots.mining().call(), rec["ProofMining"])
    check("wiring", "MiningLots.token = ProofToken", lots.token().call(), rec["ProofToken"])
    check("wiring", "ProofMarket.proof = ProofToken", mk.proof().call(), rec["ProofToken"])
    check("wiring", "ProofMarket.feeRecipient = Treasury", mk.feeRecipient().call(), rec["Treasury"])
    check("wiring", "LotMarket.lots = MiningLots", lm.lots().call(), rec["MiningLots"])
    check("wiring", "LotMarket.feeRecipient = Treasury", lm.feeRecipient().call(), rec["Treasury"])
    check("wiring", "Treasury.owner = treasury owner", tr.owner().call(), rec["marketConfig"]["treasuryOwner"])
    check("wiring", "ProofMining.feeRecipient = treasury owner", m.feeRecipient().call(), rec["config"]["feeRecipient"])
    quotes = sorted(rec["quotes"].values())
    check("wiring", "ProofMarket quote tokens = USDT, USDC, WBNB", sorted(mk.quoteTokens().call()), quotes)
    check("wiring", "LotMarket quote tokens = USDT, USDC, WBNB", sorted(lm.quoteTokens().call()), quotes)

    # 3. Parameters.
    c = rec["config"]
    for k, v in (("genesis", int(c["startTime"])), ("epochLength", int(c["epochLength"])), ("submissionGrace", int(c["submissionGrace"])),
                 ("tableSize", int(c["tableSize"])), ("initialEpochReward", int(c["initialEpochReward"])),
                 ("halvingInterval", int(c["halvingInterval"])), ("minDifficultyFloor", int(c["minDifficultyFloor"])),
                 ("targetSubmissions", int(c["targetSubmissions"])), ("feeBps", int(c["feeBps"])), ("maxSupply", int(c["maxSupply"]))):
        check("parameters", f"ProofMining.{k}", getattr(m, k)().call(), v)
    from web3 import Web3 as _W
    check("parameters", "job format v2 (header commits to the difficulty)", bytes(m.JOB_TAG().call()), _W.keccak(text="ProofMint.v2.job"))
    hr, rw = m.tiers().call()
    check("parameters", "ProofMining.tiers", [list(hr), list(rw)], [[int(x) for x in c["tierHashrate"]], [int(x) for x in c["tierReward"]]])
    check("parameters", "ProofToken name / symbol / decimals", [tok.name().call(), tok.symbol().call(), tok.decimals().call()], [c["tokenName"], c["tokenSymbol"], 18])
    check("parameters", "ProofToken.cap = ProofMining.maxSupply", tok.cap().call(), int(c["maxSupply"]))
    check("parameters", "MiningLots.lotSize", lots.lotSize().call(), int(c["lotSize"]))
    mc = rec["marketConfig"]
    check("parameters", "ProofMarket.takerFeeBps", mk.takerFeeBps().call(), mc["takerFeeBps"])
    check("parameters", "ProofMarket.minOrderAmount", mk.minOrderAmount().call(), int(mc["minOrderProof"]))
    check("parameters", "LotMarket.takerFeeBps", lm.takerFeeBps().call(), mc["takerFeeBps"])
    check("parameters", "Treasury.delay", tr.delay().call(), mc["treasuryDelaySeconds"])

    # 4. Source: Sourcify says the published source compiles to exactly the deployed bytecode.
    for n in names:
        try:
            s = get_json(SOURCIFY.format(chain=rec["chainId"], address=rec[n]))
            check("source", f"{n} Sourcify runtime match", s.get("runtimeMatch"), "exact_match")
        except Exception as exc:
            check("source", f"{n} Sourcify runtime match", f"error: {exc}", "exact_match")

    # 5. The public site serves exactly these contracts.
    try:
        live = get_json(a.site.rstrip("/") + "/api/config")
        flat = json.dumps(live).lower()
        for n in names:
            check("site", f"/api/config names {n}", rec[n].lower() in flat, True)
        check("site", "/api/config chainId", live["chainId"], rec["chainId"])
        check("site", "/api/config genesis", live["genesis"], int(c["startTime"]))
        for retired in sorted(ROOT.glob("deployments/56-system-retired-*.json")):
            old = json.loads(retired.read_text())
            stale = [n for n in names if isinstance(old.get(n), str) and old[n].lower() in flat and old[n].lower() != rec[n].lower()]
            check("site", f"/api/config names no contract from {retired.stem}", stale, [])
    except Exception as exc:
        check("site", "/api/config reachable", f"error: {exc}", "ok")

    bad = [x for x in checks if not x["ok"]]
    report = {"verifiedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "chainId": rec["chainId"], "rpc": a.rpc,
              "site": a.site, "system": str(a.system.relative_to(ROOT)), "block": w3.eth.block_number,
              "result": "OK" if not bad else "FAIL", "checks": checks}
    a.out.write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(f"\n{len(checks) - len(bad)}/{len(checks)} checks passed -> {a.out.relative_to(ROOT)}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
