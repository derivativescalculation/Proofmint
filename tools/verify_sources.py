"""Verifies every contract of a system deployment on Sourcify (no API key needed), using the exact
constructor arguments from the deployment record.

    python tools/verify_sources.py deployments/56-system.json
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from eth_abi import encode

ROOT = Path(__file__).resolve().parents[1]
CONFIG = "(uint64,uint64,uint32,uint256,uint64,uint256,uint64,uint64,string,string,uint256,address,uint16,uint256,uint256[],uint256[])"


def main() -> None:
    rec = json.loads(Path(sys.argv[1]).read_text())
    c, mc = rec["config"], rec["marketConfig"]
    quotes = list(rec["quotes"].values())
    cfg = (int(c["epochLength"]), int(c["submissionGrace"]), int(c["tableSize"]), int(c["initialEpochReward"]),
           int(c["halvingInterval"]), int(c["minDifficultyFloor"]), int(c["targetSubmissions"]), int(c["startTime"]),
           c["tokenName"], c["tokenSymbol"], int(c["lotSize"]), c["feeRecipient"], int(c["feeBps"]), int(c["maxSupply"]),
           [int(x) for x in c["tierHashrate"]], [int(x) for x in c["tierReward"]])
    cap = int(c["maxSupply"]) or 2 * int(c["initialEpochReward"]) * int(c["halvingInterval"])
    fee, min_order = int(mc["takerFeeBps"]), int(mc["minOrderProof"])
    jobs = [
        ("ProofMining", "src/ProofMining.sol:ProofMining", encode([CONFIG], [cfg]), None),
        ("ProofToken", "src/ProofToken.sol:ProofToken", encode(["string", "string", "uint256"], [c["tokenName"], c["tokenSymbol"], cap]), None),
        ("MiningLots", "src/MiningLots.sol:MiningLots", encode(["address", "uint256"], [rec["ProofToken"], int(c["lotSize"])]), None),
        ("Treasury", "src/Treasury.sol:Treasury", encode(["address", "uint256"], [mc["treasuryOwner"], int(mc["treasuryDelaySeconds"])]), None),
        ("ProofMarket", "src/ProofMarket.sol:ProofMarket",
         encode(["address", "address", "uint256", "uint256", "address[]"], [rec["ProofToken"], rec["Treasury"], fee, min_order, quotes]), "via-ir"),
        ("LotMarket", "src/LotMarket.sol:LotMarket",
         encode(["address", "address", "uint256", "address[]"], [rec["MiningLots"], rec["Treasury"], fee, quotes]), None),
    ]
    failed = 0
    for name, target, args, profile in jobs:
        cmd = ["forge", "verify-contract", rec[name], target, "--chain", str(rec["chainId"]), "--verifier", "sourcify",
               "--constructor-args", "0x" + args.hex(), "--watch"]
        cmd += ["--compilation-profile", profile or "default"]  # ProofMarket is built with via-IR (foundry.toml)
        res = subprocess.run(cmd, cwd=ROOT / "contracts", capture_output=True, text=True)
        out = (res.stdout + res.stderr).strip().splitlines()
        status = next((line for line in reversed(out) if any(w in line.lower() for w in ("verified", "match", "error", "fail"))), out[-1] if out else "")
        print(f"{name:12s} {rec[name]}  {status.strip()[:160]}")
        failed += res.returncode != 0
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
