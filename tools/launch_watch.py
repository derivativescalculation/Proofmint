"""Read-only launch-day watch for a deployment: start time, epochs, proofs, rewards, supply, then (optionally)
the independent audit. Exits non-zero if something is wrong.

    python tools/launch_watch.py --system deployments/56-system.json [--audit] [--follow 60]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

ROOT = Path(__file__).resolve().parents[1]
ABI = lambda n: json.loads((ROOT / f"miner/proofminer/abi/{n}.json").read_text())


def snapshot(w3, rec) -> dict:
    m = w3.eth.contract(rec["ProofMining"], abi=ABI("ProofMining")).functions
    t = w3.eth.contract(rec["ProofToken"], abi=ABI("ProofToken")).functions
    now = w3.eth.get_block("latest")["timestamp"]
    g, L = m.genesis().call(), m.epochLength().call()
    last = m.lastOpenedEpoch().call()
    st = m.epochState(last).call()
    return {"chainTime": now, "startsIn": max(0, g - now), "started": m.started().call(), "currentEpoch": (now - g) // L if now >= g else None,
            "lastOpenedEpoch": last, "lastEpochWork": st[2], "lastEpochProofs": st[3], "lastEpochReward": st[4] / 1e18,
            "proofs": m.proofCount().call(), "emissionAssigned": m.emissionAssigned().call() / 1e18, "supply": t.totalSupply().call() / 1e18}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--system", type=Path, default=ROOT / "deployments/56-system.json")
    ap.add_argument("--rpc", default="https://bsc-dataseed.bnbchain.org")
    ap.add_argument("--logs-rpc", default="https://bsc-rpc.publicnode.com")
    ap.add_argument("--audit", action="store_true", help="also run the independent audit")
    ap.add_argument("--follow", type=int, default=0, help="repeat every N seconds")
    a = ap.parse_args()
    rec = json.loads(a.system.read_text())
    w3 = Web3(Web3.HTTPProvider(a.rpc, request_kwargs={"timeout": 30}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
    problems = 0
    while True:
        s = snapshot(w3, rec)
        ts = datetime.fromtimestamp(s["chainTime"], timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        if s["currentEpoch"] is None:
            print(f"{ts}  not started; mining opens in {s['startsIn'] // 3600} h {s['startsIn'] % 3600 // 60} min")
        else:
            lag = s["currentEpoch"] - s["lastOpenedEpoch"]
            print(f"{ts}  epoch {s['currentEpoch']} (last opened {s['lastOpenedEpoch']}: {s['lastEpochProofs']} proofs, "
                  f"reward {s['lastEpochReward']:g}) | proofs {s['proofs']} | assigned {s['emissionAssigned']:,.2f} | supply {s['supply']:,.2f}")
            if s["started"] and s["emissionAssigned"] + 1e-9 < s["supply"]:
                print("  PROBLEM: supply exceeds assigned emission"); problems += 1
            if lag > 2:
                print(f"  note: {lag} epochs without activity (nobody mined, or miners cannot reach the chain)")
        if a.audit:
            r = subprocess.run([sys.executable, "-m", "reference.audit", "--rpc", a.rpc, "--logs-rpc", a.logs_rpc,
                                "--contract", rec["ProofMining"], "--deployment", str(a.system)], cwd=ROOT, capture_output=True, text=True)
            tail = [x for x in (r.stdout + r.stderr).splitlines() if x.strip()][-2:]
            print("  audit:", " | ".join(tail))
            problems += r.returncode != 0
        if not a.follow:
            break
        time.sleep(a.follow)
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
