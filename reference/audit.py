"""Independent auditor: re-verifies every proof the contract accepted, using only on-chain data and
the Python reference (no miner or contract code).

    python -m reference.audit --rpc http://127.0.0.1:8545 --contract 0x...

Checks, for every ProofInscribed event:
  - the job header recomputed from (chain id, contract, epoch, challenge, beneficiary, tip) matches,
  - the Autolykos v2 hit recomputed in Python equals the hit the contract logged,
  - hit < 2^256 / difficulty,
  - no (header, nonce) pair appears twice,
and that the credited work and minted supply agree with the events.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from web3 import Web3

from .protocol import check, job_header

ABI = Path(__file__).resolve().parents[1] / "miner/proofminer/abi"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--rpc", required=True)
    p.add_argument("--contract", required=True)
    p.add_argument("--from-block", type=int, default=0)
    args = p.parse_args()

    w3 = Web3(Web3.HTTPProvider(args.rpc))
    mining = w3.eth.contract(Web3.to_checksum_address(args.contract), abi=json.loads((ABI / "ProofMining.json").read_text()))
    token = w3.eth.contract(mining.functions.token().call(), abi=json.loads((ABI / "ProofToken.json").read_text()))
    n = mining.functions.tableSize().call()
    chain_id = w3.eth.chain_id

    challenges = {e.args.epoch: e.args.challenge for e in mining.events.EpochOpened.get_logs(from_block=args.from_block)}
    proofs = mining.events.ProofInscribed.get_logs(from_block=args.from_block)
    seen, work, total, errors = set(), defaultdict(int), defaultdict(int), 0
    for ev in proofs:
        a = ev.args
        tip_work = a.difficulty * a.tipBps // 10_000
        header = job_header(chain_id, mining.address, a.epoch, challenges[a.epoch], a.beneficiary, a.tipBps)
        ok, h = check(header, a.nonce, a.epoch, n, a.difficulty)
        dup = (header, a.nonce) in seen
        seen.add((header, a.nonce))
        if not ok or h != a.hit or dup:
            errors += 1
            print(f"  BAD proof #{a.proofId}: valid={ok} hit_match={h == a.hit} duplicate={dup}")
        work[(a.epoch, a.beneficiary)] += a.difficulty - tip_work
        work[(a.epoch, a.submitter)] += tip_work
        total[a.epoch] += a.difficulty

    for (epoch, acct), w in work.items():
        if w and mining.functions.workOf(epoch, acct).call() != w:
            errors += 1
            print(f"  work mismatch epoch {epoch} {acct}")
    for epoch, t in total.items():
        if mining.functions.epochState(epoch).call()[2] != t:
            errors += 1
            print(f"  total work mismatch epoch {epoch}")

    claims = mining.events.Claimed.get_logs(from_block=args.from_block)
    minted = sum(c.args.amount for c in claims)
    supply = token.functions.totalSupply().call()
    if minted != supply:
        errors += 1
        print(f"  supply mismatch: claims {minted} vs totalSupply {supply}")
    for c in claims:
        expected = mining.functions.epochReward(c.args.epoch).call() * work[(c.args.epoch, c.args.account)] // total[c.args.epoch]
        if expected != c.args.amount:
            errors += 1
            print(f"  claim mismatch epoch {c.args.epoch} {c.args.account}: {c.args.amount} vs {expected}")

    print(f"audited {len(proofs)} proofs over {len(total)} epochs, {len(claims)} claims, "
          f"supply {Web3.from_wei(supply, 'ether')} PROOF (cap {Web3.from_wei(token.functions.cap().call(), 'ether')})")
    print("RESULT:", "OK - every proof independently re-verified" if errors == 0 else f"{errors} ERRORS")


if __name__ == "__main__":
    main()
