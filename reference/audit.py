"""Independent auditor for a ProofMining deployment.

    python -m reference.audit --rpc URL --contract 0x... [--from-block N] [--deployment deployments/97.json] [--js]

It rebuilds the protocol state from raw on-chain events and block headers. It trusts none of
the contract's own views or derived values, and shares no code with the miner except the Python
Autolykos reference; `--js` cross-checks every hit with an independent JavaScript implementation.

Checks:
  Configuration   immutables match the deployment record, cap == 2 * reward * halvingInterval,
                  the token's only minter is the mining contract.
  Challenges      every EpochOpened challenge == keccak(prev, entropy, epoch, parentBlockHash), the
                  logged entropy equals the entropy chain recomputed from every proof, and
                  parentBlockHash equals the real parent of the block that emitted the event.
  Difficulty      every epoch minimum follows the retarget rule from the previous opened epoch.
  Proofs          header recomputed, Autolykos v2 hit recomputed (and equal to the logged hit),
                  hit < 2^256 / d, minDifficulty <= d <= 2^128, tip <= 100%, epoch opened before the
                  proof, block time inside the epoch's submission window, no duplicate (header, nonce).
  Accounting      per-account work and per-epoch totals equal the contract's storage.
  Claims          at most once per (epoch, account), only after the window, amount equals
                  floor(reward * work / totalWork), per-epoch claims <= epoch reward.
  Supply          every mint (Transfer from 0x0) is matched by a Claimed event, total supply equals
                  the sum of claims and is <= cap.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

from eth_abi import encode
from eth_utils import keccak
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

from .protocol import JOB_TAG, MAX_UINT256, job_header
from .autolykos2 import hit as ref_hit

ROOT = Path(__file__).resolve().parents[1]
ABI = ROOT / "miner/proofminer/abi"
MAX_DIFFICULTY = 1 << 128
ZERO = "0x0000000000000000000000000000000000000000"


class Report:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.checks = 0

    def ok(self, cond: bool, msg: str) -> None:
        self.checks += 1
        if not cond:
            self.errors.append(msg)
            print("  FAIL:", msg)


def get_logs(event, start: int, end: int, step: int, retries: int = 6):
    """eth_getLogs in block windows. `event` may be a list of the same event bound to several endpoints;
    a window that keeps failing on one endpoint is retried on the next. Public BSC log endpoints change
    their limits ("exceed maximum block range 25", "only the latest 250 blocks") and rate-limit
    (-32005 "limit exceeded", HTTP 429, "Remote Error"). Range errors shrink the window; transient errors
    back off. A window is never skipped: if every endpoint fails, this raises."""
    events = event if isinstance(event, list) else [event]
    out = []
    lo = start
    while lo <= end:
        hi = min(lo + step - 1, end)
        got, errors = None, []
        for ev in events:
            for attempt in range(retries):
                try:
                    got = ev.get_logs(from_block=lo, to_block=hi)
                    break
                except Exception as exc:
                    msg = str(exc).lower()
                    if "maximum block range" in msg and step > 1:
                        step = max(1, step // 2)
                        hi = min(lo + step - 1, end)
                        continue
                    errors.append(msg[:80])
                    if not any(k in msg for k in ("limit", "429", "too many", "timed out", "remote error", "timeout")):
                        break  # not transient on this endpoint: try the next one
                    time.sleep(min(2 ** attempt, 20))
            if got is not None:
                break
        if got is None:
            raise RuntimeError(f"eth_getLogs failed for blocks {lo}-{hi} on every endpoint: {errors[-3:]}")
        out.extend(got)
        lo = hi + 1
    return out


def events_from_receipts(w3, mining, token, tx_files: list[Path]):
    """Collects this deployment's events from the receipts of known transactions (no eth_getLogs).
    Completeness is proven separately against on-chain counters (see `check_completeness`)."""
    from web3.logs import DISCARD

    hashes = []
    for f in tx_files:
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                h = json.loads(line).get("tx")
                if h and h not in hashes:
                    hashes.append(h)
    found = {"EpochOpened": [], "ProofInscribed": [], "Claimed": [], "Transfer": []}
    for h in hashes:
        rc = w3.eth.get_transaction_receipt(h)
        for name in ("EpochOpened", "ProofInscribed", "Claimed"):
            found[name] += [e for e in getattr(mining.events, name)().process_receipt(rc, errors=DISCARD)
                            if e.address == mining.address]
        found["Transfer"] += [e for e in token.events.Transfer().process_receipt(rc, errors=DISCARD)
                              if e.address == token.address]
    return found, len(hashes)


def check_completeness(r, mining, token, opened, proofs, claims, mints) -> None:
    """Proves no event was missed, using contract state: proofs are numbered 1..proofCount, every epoch
    with a challenge has an EpochOpened event, epoch totals match, and supply equals the sum of mints."""
    f = mining.functions
    r.ok(f.proofCount().call() == len(proofs), f"proofCount {f.proofCount().call()} != {len(proofs)} ProofInscribed events found")
    seen_epochs = {e.args.epoch for e in opened}
    last = f.lastOpenedEpoch().call()
    for e in range(0, last + 1):
        st = f.epochState(e).call()
        r.ok((st[0] != bytes(32)) == (e in seen_epochs), f"epoch {e}: opened on chain but its EpochOpened event is missing (or vice versa)")
        n = sum(1 for p in proofs if p.args.epoch == e)
        r.ok(st[3] == n, f"epoch {e}: {st[3]} submissions on chain, {n} ProofInscribed events found")
    supply = token.functions.totalSupply().call()
    r.ok(supply == sum(c.args.amount for c in claims) == sum(t.args.value for t in mints),
         "supply, Claimed events and mint Transfers disagree: an event is missing")


def js_hits(queries: list[dict]) -> list[int]:
    script = ROOT / "tools/js-verifier/hit-batch.mjs"
    stdin = "\n".join(json.dumps(q) for q in queries) + "\n"
    res = subprocess.run(["node", str(script)], input=stdin, capture_output=True, text=True, check=True)
    return [int(line, 16) for line in res.stdout.split()]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--rpc", required=True)
    p.add_argument("--contract", required=True)
    p.add_argument("--from-block", type=int, default=None, help="defaults to the deployment block when --deployment is given")
    p.add_argument("--deployment", type=Path, help="deployment record to compare the configuration against")
    p.add_argument("--log-step", type=int, default=5000, help="eth_getLogs block range per request")
    p.add_argument("--logs-rpc", help="comma-separated endpoints for eth_getLogs, tried in order per window "
                                      "(BSC mainnet: https://bsc-mainnet.gateway.tatum.io,https://1rpc.io/bnb)")
    p.add_argument("--js", action="store_true", help="also recompute every hit with the independent JS implementation")
    p.add_argument("--tx-files", help="comma-separated JSON-lines files with 'tx' hashes: read events from those "
                                      "receipts instead of eth_getLogs, then prove completeness against contract state")
    args = p.parse_args()

    w3 = Web3(Web3.HTTPProvider(args.rpc, request_kwargs={"timeout": 60}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)  # BSC extraData > 32 bytes
    addr = Web3.to_checksum_address(args.contract)
    m = w3.eth.contract(addr, abi=json.loads((ABI / "ProofMining.json").read_text()))
    tok = w3.eth.contract(m.functions.token().call(), abi=json.loads((ABI / "ProofToken.json").read_text()))
    if args.logs_rpc:
        ml, tokl = [], []
        for url in args.logs_rpc.split(","):
            wl = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 60}))
            wl.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
            if wl.eth.chain_id != w3.eth.chain_id:
                sys.exit(f"--logs-rpc {url} is on a different chain")
            ml.append(wl.eth.contract(addr, abi=m.abi))
            tokl.append(wl.eth.contract(tok.address, abi=tok.abi))
    else:
        ml, tokl = [m], [tok]
    ev = lambda contracts, name: [getattr(c.events, name) for c in contracts]
    chain_id = w3.eth.chain_id
    f = m.functions
    cfg = dict(
        genesis=f.genesis().call(), epochLength=f.epochLength().call(), submissionGrace=f.submissionGrace().call(),
        tableSize=f.tableSize().call(), initialEpochReward=f.initialEpochReward().call(),
        halvingInterval=f.halvingInterval().call(), minDifficultyFloor=f.minDifficultyFloor().call(),
        targetSubmissions=f.targetSubmissions().call(),
    )
    r = Report()
    head = w3.eth.block_number
    dep = json.loads(args.deployment.read_text()) if args.deployment else None
    start = args.from_block if args.from_block is not None else (dep["block"] if dep else 0)

    # -- configuration -----------------------------------------------------------------------------
    print(f"auditing {addr} on chain {chain_id}, blocks {start}..{head}")
    if dep:
        r.ok(Web3.to_checksum_address(dep["ProofMining"]) == addr, "deployment record is for a different contract")
        for k, v in dep["config"].items():
            if k in ("tokenName", "tokenSymbol"):
                actual = tok.functions.name().call() if k == "tokenName" else tok.functions.symbol().call()
                r.ok(actual == v, f"token {k}: chain {actual!r} != record {v!r}")
            elif k == "startTime":
                if int(v):
                    r.ok(cfg["genesis"] == int(v), f"genesis {cfg['genesis']} != startTime {v}")
            else:
                r.ok(cfg[k] == int(v), f"config {k}: chain {cfg[k]} != record {v}")
    cap = tok.functions.cap().call()
    r.ok(cap == 2 * cfg["initialEpochReward"] * cfg["halvingInterval"], "token cap does not match the emission schedule")
    r.ok(tok.functions.minter().call() == addr, "token minter is not the mining contract")

    def epoch_end(e: int) -> int:
        return cfg["genesis"] + (e + 1) * cfg["epochLength"]

    def reward(e: int) -> int:
        k = e // cfg["halvingInterval"]
        return 0 if k >= 256 else cfg["initialEpochReward"] >> k

    # -- events, merged in chain order -------------------------------------------------------------
    if args.tx_files:
        found, ntx = events_from_receipts(w3, m, tok, [Path(x) for x in args.tx_files.split(",")])
        opened, proofs, claims = found["EpochOpened"], found["ProofInscribed"], found["Claimed"]
        mints = [t for t in found["Transfer"] if t.args["from"] == ZERO]
        print(f"  events read from {ntx} transaction receipts (no eth_getLogs)")
    else:
        opened = get_logs(ev(ml, "EpochOpened"), start, head, args.log_step)
        proofs = get_logs(ev(ml, "ProofInscribed"), start, head, args.log_step)
        claims = get_logs(ev(ml, "Claimed"), start, head, args.log_step)
        mints = [t for t in get_logs(ev(tokl, "Transfer"), start, head, args.log_step) if t.args["from"] == ZERO]
    check_completeness(r, m, tok, opened, proofs, claims, mints)
    stream = sorted(opened + proofs, key=lambda e: (e.blockNumber, e.logIndex))

    blocks: dict[int, dict] = {}

    def block(n: int) -> dict:
        if n not in blocks:
            blocks[n] = w3.eth.get_block(n)
        return blocks[n]

    entropy = b"\x00" * 32
    challenge: dict[int, bytes] = {}
    min_diff: dict[int, int] = {}
    subs = defaultdict(int)
    last_opened: int | None = None
    seen: set[bytes] = set()
    work = defaultdict(int)
    total = defaultdict(int)
    js_queue: list[tuple[dict, int, int]] = []

    for ev in stream:
        a = ev.args
        if ev.event == "EpochOpened":
            e = a.epoch
            prev = challenge[last_opened] if last_opened is not None else keccak(encode(["bytes32", "uint256", "address"], [JOB_TAG, chain_id, addr]))
            parent = block(ev.blockNumber)["parentHash"]
            r.ok(a.parentBlockHash == bytes(parent), f"epoch {e}: logged parent hash is not the real parent block")
            r.ok(a.entropy == entropy, f"epoch {e}: logged entropy differs from the recomputed proof hash chain")
            expect = keccak(encode(["bytes32", "bytes32", "uint256", "bytes32"], [prev, entropy, e, bytes(parent)]))
            r.ok(a.challenge == expect, f"epoch {e}: challenge is not derived as specified")
            if last_opened is None:
                want = cfg["minDifficultyFloor"]
            else:
                d = min_diff[last_opened]
                if e == last_opened + 1:
                    want = min(max(d * subs[last_opened] // cfg["targetSubmissions"], d // 2), d * 2)
                else:
                    idle = e - last_opened - 1
                    want = 0 if idle >= 128 else d >> idle
                want = min(max(want, cfg["minDifficultyFloor"]), MAX_DIFFICULTY)
            r.ok(a.minDifficulty == want, f"epoch {e}: minDifficulty {a.minDifficulty} != retarget rule {want}")
            r.ok(last_opened is None or e > last_opened, f"epoch {e} opened out of order")
            ts = block(ev.blockNumber)["timestamp"]
            r.ok(cfg["genesis"] + e * cfg["epochLength"] <= ts < epoch_end(e), f"epoch {e} opened outside its own time span")
            challenge[e], min_diff[e], last_opened = a.challenge, a.minDifficulty, e
            continue

        # ProofInscribed
        e, d = a.epoch, a.difficulty
        tag = f"proof #{a.proofId}"
        r.ok(e in challenge, f"{tag}: epoch {e} was never opened")
        if e not in challenge:
            continue
        header = job_header(chain_id, addr, e, challenge[e], a.beneficiary, a.tipBps)
        key = keccak(header + a.nonce.to_bytes(8, "big"))
        h = ref_hit(header, a.nonce.to_bytes(8, "big"), e, cfg["tableSize"])
        r.ok(h == a.hit, f"{tag}: recomputed hit differs from logged hit")
        r.ok(h < MAX_UINT256 // d, f"{tag}: hit does not meet difficulty {d}")
        r.ok(min_diff[e] <= d <= MAX_DIFFICULTY, f"{tag}: difficulty {d} outside [{min_diff[e]}, 2^128]")
        r.ok(a.tipBps <= 10_000, f"{tag}: tip above 100%")
        r.ok(key not in seen, f"{tag}: duplicate (header, nonce)")
        r.ok(block(ev.blockNumber)["timestamp"] < epoch_end(e) + cfg["submissionGrace"], f"{tag}: accepted after its window")
        seen.add(key)
        tip = d * a.tipBps // 10_000
        work[(e, a.beneficiary)] += d - tip
        work[(e, a.submitter)] += tip
        total[e] += d
        subs[e] += 1
        entropy = keccak(encode(["bytes32", "bytes32", "uint256"], [entropy, key, h]))
        if args.js:
            js_queue.append(({"msg": "0x" + header.hex(), "nonce": str(a.nonce), "height": e, "n": cfg["tableSize"]}, h, a.proofId))

    r.ok([p.args.proofId for p in sorted(proofs, key=lambda x: (x.blockNumber, x.logIndex))] == list(range(1, len(proofs) + 1)),
         "proof ids are not sequential from 1")

    if js_queue:
        got = js_hits([q for q, _, _ in js_queue])
        for (q, h, pid), g in zip(js_queue, got):
            r.ok(g == h, f"proof #{pid}: JavaScript implementation disagrees with the Python reference")
        print(f"  JS cross-check: {len(got)} hits recomputed independently")

    # -- accounting vs storage ---------------------------------------------------------------------
    for (e, acct), w in work.items():
        if w:
            r.ok(f.workOf(e, acct).call() == w, f"epoch {e} {acct}: storage work differs from events")
    for e, t in total.items():
        st = f.epochState(e).call()
        r.ok(st[2] == t and st[3] == subs[e], f"epoch {e}: storage totals differ from events")

    # -- claims and supply -------------------------------------------------------------------------
    claimed_pairs, per_epoch = set(), defaultdict(int)
    for c in claims:
        e, acct, amt = c.args.epoch, c.args.account, c.args.amount
        r.ok((e, acct) not in claimed_pairs, f"epoch {e} {acct}: claimed twice")
        claimed_pairs.add((e, acct))
        r.ok(block(c.blockNumber)["timestamp"] >= epoch_end(e) + cfg["submissionGrace"], f"epoch {e} {acct}: claimed before its window closed")
        expect = reward(e) * work[(e, acct)] // total[e] if total[e] else 0
        r.ok(amt == expect, f"epoch {e} {acct}: claimed {amt}, expected {expect}")
        per_epoch[e] += amt
    for e, s in per_epoch.items():
        r.ok(s <= reward(e), f"epoch {e}: claims {s} exceed the epoch reward {reward(e)}")
    minted = sum(t.args.value for t in mints)
    supply = tok.functions.totalSupply().call()
    r.ok(minted == sum(c.args.amount for c in claims), "mints that are not matched by Claimed events")
    r.ok(supply == minted and supply <= cap, f"total supply {supply} vs mints {minted}, cap {cap}")

    print(f"audited {len(opened)} epochs opened, {len(proofs)} proofs, {len(claims)} claims; "
          f"supply {Web3.from_wei(supply, 'ether')} {tok.functions.symbol().call()} of cap {Web3.from_wei(cap, 'ether')}; {r.checks} checks")
    print("RESULT:", "OK - every proof, challenge, claim and mint independently re-derived" if not r.errors else f"{len(r.errors)} ERRORS")
    sys.exit(1 if r.errors else 0)


if __name__ == "__main__":
    main()
