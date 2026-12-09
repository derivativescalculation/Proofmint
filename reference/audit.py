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

from .protocol import JOB_TAG, JOB_TAG_V1, MAX_UINT256, job_header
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


LOT_EVENTS = ("Credited", "LotIssued", "Redeemed", "Withdrawn")


def events_from_receipts(w3, mining, token, tx_files: list[Path], lots=None):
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
    found = {"EpochOpened": [], "ProofInscribed": [], "Claimed": [], "MiningFee": [], "Transfer": [], "LotTransfer": []}
    found.update({n: [] for n in LOT_EVENTS})
    for h in hashes:
        rc = w3.eth.get_transaction_receipt(h)
        for name in ("EpochOpened", "ProofInscribed", "Claimed", "MiningFee"):
            if not any(x.get("name") == name for x in mining.abi):
                continue
            found[name] += [e for e in getattr(mining.events, name)().process_receipt(rc, errors=DISCARD)
                            if e.address == mining.address]
        found["Transfer"] += [e for e in token.events.Transfer().process_receipt(rc, errors=DISCARD)
                              if e.address == token.address]
        if lots is not None:
            for name in LOT_EVENTS:
                found[name] += [e for e in getattr(lots.events, name)().process_receipt(rc, errors=DISCARD)
                                if e.address == lots.address]
            found["LotTransfer"] += [e for e in lots.events.Transfer().process_receipt(rc, errors=DISCARD)
                                     if e.address == lots.address]
    return found, len(hashes)


def audit_lots(r, token, lots, claims, mints, ev, accounts_hint=(), fees=(), fee_recipient=None) -> dict:
    """Independently reconstructs mining-lot accounting from raw events, in chain order, and checks it
    against contract state:
      - every Claimed is matched by a Credited (same tx, epoch, account, amount), and every mint goes to
        MiningLots: entitlement comes only from verified claims;
      - each account's entitlement stream is consumed in order by lots (offset == lot.entitlementStart)
        and withdrawals, never beyond what was credited;
      - lot ids are sequential and unique; ownership is tracked through every transfer; each lot is
        redeemed at most once, by its owner at that moment, for exactly lotSize;
      - counters, per-account progress and full backing (balance == outstanding * lotSize + sum progress)."""
    L = lots.functions.lotSize().call()

    def key(e):
        return (bytes(e.transactionHash), e.args.epoch, e.args.account, e.args.amount)

    r.ok(sorted(map(key, claims)) == sorted(map(key, ev["Credited"])),
         "Claimed and Credited events differ: some entitlement is not backed by a verified claim (or vice versa)")
    fee_mints = sorted((bytes(t.transactionHash), t.args.value) for t in mints if t.args.to != lots.address)
    r.ok(all(t.args.to in (lots.address, fee_recipient) for t in mints),
         "a PROOF mint went somewhere other than MiningLots or the mining-fee recipient")
    r.ok(fee_mints == sorted((bytes(f.transactionHash), f.args.fee) for f in fees),
         "mints outside MiningLots do not match the MiningFee events one to one")

    tagged = []
    for kind in ("Credited", "LotIssued", "Withdrawn", "Redeemed", "LotTransfer"):
        tagged += [(kind, e) for e in ev[kind]]
    tagged.sort(key=lambda x: (x[1].blockNumber, x[1].logIndex))
    credited, consumed = defaultdict(int), defaultdict(int)
    owner, last_owner = {}, {}
    issued, redeemed, next_id, withdrawn = set(), set(), 1, 0
    for kind, e in tagged:
        a = e.args
        if kind == "Credited":
            credited[a.account] += a.amount
        elif kind == "LotTransfer":
            frm, to, tid = a["from"], a["to"], a["tokenId"]
            if frm == ZERO:
                r.ok(tid not in owner and tid not in redeemed, f"lot {tid} minted twice")
                owner[tid] = to
            elif to == ZERO:
                r.ok(owner.get(tid) == frm, f"lot {tid} burned by a non-owner")
                last_owner[tid] = owner.pop(tid, None)
            else:
                r.ok(owner.get(tid) == frm, f"lot {tid} transferred by a non-owner")
                owner[tid] = to
        elif kind == "LotIssued":
            r.ok(a.id == next_id, f"lot id {a.id} out of sequence (expected {next_id})")
            next_id = a.id + 1
            r.ok(owner.get(a.id) == a.miner, f"lot {a.id} not minted to its miner")
            r.ok(a.entitlementStart == consumed[a.miner],
                 f"lot {a.id} provenance offset {a.entitlementStart} != stream position {consumed[a.miner]}")
            consumed[a.miner] += L
            r.ok(consumed[a.miner] <= credited[a.miner], f"lot {a.id} exceeds {a.miner}'s verified entitlement")
            issued.add(a.id)
        elif kind == "Withdrawn":
            consumed[a.account] += a.amount
            withdrawn += a.amount
            r.ok(consumed[a.account] <= credited[a.account], f"withdrawal exceeds {a.account}'s verified entitlement")
        elif kind == "Redeemed":
            r.ok(a.id in issued, f"redeemed lot {a.id} was never issued")
            r.ok(a.id not in redeemed, f"lot {a.id} redeemed twice")
            r.ok(a.amount == L, f"lot {a.id} redeemed for {a.amount}, not lotSize {L}")
            r.ok(last_owner.get(a.id) == a.owner, f"lot {a.id} redemption paid someone other than its owner")
            redeemed.add(a.id)
    f = lots.functions
    outstanding = len(issued) - len(redeemed)
    r.ok(f.nextLotId().call() == next_id and f.totalIssued().call() == len(issued),
         "lot issuance counters differ: a LotIssued event is missing")
    r.ok(f.totalRedeemed().call() == len(redeemed) and f.outstanding().call() == outstanding,
         "redemption counters differ: an event is missing")
    r.ok(f.totalWithdrawn().call() == withdrawn, "withdrawal total differs: a Withdrawn event is missing")
    progress_sum = 0
    for acct in set(credited) | set(accounts_hint):
        prog = credited[acct] - consumed[acct]
        progress_sum += prog
        r.ok(f.progress(acct).call() == prog, f"{acct}: on-chain progress differs from reconstruction")
        r.ok(f.credited(acct).call() == credited[acct] and f.consumed(acct).call() == consumed[acct],
             f"{acct}: stream counters differ")
    bal = token.functions.balanceOf(lots.address).call()
    r.ok(bal == outstanding * L + progress_sum,
         f"MiningLots holds {bal}, liabilities {outstanding * L + progress_sum}: not fully backed")
    for i in sorted(owner):
        try:
            onchain_owner = f.ownerOf(i).call()
        except Exception:  # burned on chain but still outstanding in the reconstruction: an event is missing
            onchain_owner = None
        r.ok(onchain_owner == owner[i], f"lot {i}: on-chain owner {onchain_owner} differs from reconstruction {owner[i]}")
    return {"lots_issued": len(issued), "lots_redeemed": len(redeemed), "lots_outstanding": outstanding,
            "withdrawn": withdrawn, "lot_size": L, "backing": bal}




def check_completeness(r, mining, token, opened, proofs, claims, mints, fees=()) -> None:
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
    r.ok(supply == sum(c.args.amount for c in claims) + sum(x.args.fee for x in fees) == sum(t.args.value for t in mints),
         "supply, Claimed + MiningFee events and mint Transfers disagree: an event is missing")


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
    try:
        tier_hs, tier_rw = m.functions.tiers().call()
        tiered = True
    except Exception:  # deployments before participation tiers (e.g. the tPROOF mainnet test)
        m = w3.eth.contract(addr, abi=json.loads((ABI / "ProofMiningV1.json").read_text()))
        tier_hs, tier_rw, tiered = [], [], False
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
    # Job format: v2 headers commit to the difficulty; retired deployments used v1 headers without it.
    header_has_difficulty = bytes(f.JOB_TAG().call()) == JOB_TAG
    cfg = dict(
        genesis=f.genesis().call(), epochLength=f.epochLength().call(), submissionGrace=f.submissionGrace().call(),
        tableSize=f.tableSize().call(), initialEpochReward=f.initialEpochReward().call(),
        halvingInterval=f.halvingInterval().call(), minDifficultyFloor=f.minDifficultyFloor().call(),
        targetSubmissions=f.targetSubmissions().call(),
    )
    if tiered:
        cfg["maxSupply"] = f.maxSupply().call()
        cfg["tierHashrate"], cfg["tierReward"] = list(tier_hs), list(tier_rw)
    has_fee = any(x.get("name") == "feeBps" for x in m.abi)
    try:  # deployments before the mining fee have neither getter
        cfg["feeBps"], cfg["feeRecipient"] = (f.feeBps().call(), f.feeRecipient().call()) if has_fee else (0, ZERO)
    except Exception:
        cfg["feeBps"], cfg["feeRecipient"] = 0, ZERO
    r = Report()
    head = w3.eth.block_number
    dep = json.loads(args.deployment.read_text()) if args.deployment else None
    start = args.from_block if args.from_block is not None else (dep["block"] if dep else 0)

    # -- configuration -----------------------------------------------------------------------------
    print(f"auditing {addr} on chain {chain_id}, blocks {start}..{head}")
    if dep:
        r.ok(Web3.to_checksum_address(dep["ProofMining"]) == addr, "deployment record is for a different contract")
        for k, v in dep["config"].items():
            if k == "lotSize":
                has_lots = any(x.get("name") == "lots" for x in m.abi) and m.functions.lots().call() != ZERO
                onchain = (w3.eth.contract(m.functions.lots().call(), abi=json.loads((ABI / "MiningLots.json").read_text()))
                           .functions.lotSize().call() if has_lots else 0)
                r.ok(onchain == int(v), f"lotSize: chain {onchain} != record {v}")
            elif k in ("tokenName", "tokenSymbol"):
                actual = tok.functions.name().call() if k == "tokenName" else tok.functions.symbol().call()
                r.ok(actual == v, f"token {k}: chain {actual!r} != record {v!r}")
            elif k in ("tierHashrate", "tierReward"):
                r.ok([int(x) for x in v] == cfg.get(k, []), f"{k}: chain {cfg.get(k)} != record {v}")
            elif k == "maxSupply":
                if int(v):
                    r.ok(cfg.get("maxSupply") == int(v), f"maxSupply: chain {cfg.get('maxSupply')} != record {v}")
            elif k == "feeRecipient":
                r.ok(Web3.to_checksum_address(cfg["feeRecipient"]) == Web3.to_checksum_address(v), f"feeRecipient: chain {cfg['feeRecipient']} != record {v}")
            elif k == "feeBps":
                r.ok(cfg["feeBps"] == int(v), f"feeBps: chain {cfg['feeBps']} != record {v}")
            elif k == "startTime":
                if int(v):
                    r.ok(cfg["genesis"] == int(v), f"genesis {cfg['genesis']} != startTime {v}")
            else:
                r.ok(cfg[k] == int(v), f"config {k}: chain {cfg[k]} != record {v}")
    cap = tok.functions.cap().call()
    if tiered:
        r.ok(cap == cfg["maxSupply"], "token cap does not match maxSupply")
    else:
        r.ok(cap == 2 * cfg["initialEpochReward"] * cfg["halvingInterval"], "token cap does not match the emission schedule")
    r.ok(tok.functions.minter().call() == addr, "token minter is not the mining contract")

    def epoch_end(e: int) -> int:
        return cfg["genesis"] + (e + 1) * cfg["epochLength"]

    def base_reward(e: int) -> int:
        k = e // cfg["halvingInterval"]
        return 0 if k >= 256 else cfg["initialEpochReward"] >> k

    reward_of: dict[int, int] = {}  # tiered contracts: the reward assigned to each epoch when it opened

    def reward(e: int) -> int:
        return reward_of.get(e, 0) if tiered else base_reward(e)

    def tier_reward(e: int, hashrate: int) -> int:
        k = e // cfg["halvingInterval"]
        rw = base_reward(e)
        for th, tr in zip(cfg["tierHashrate"], cfg["tierReward"]):
            if hashrate >= th:
                rw = 0 if k >= 256 else tr >> k
        return rw

    # -- events, merged in chain order -------------------------------------------------------------
    lots_addr = m.functions.lots().call() if any(x.get("name") == "lots" for x in m.abi) else ZERO
    lots = w3.eth.contract(lots_addr, abi=json.loads((ABI / "MiningLots.json").read_text())) if lots_addr != ZERO else None
    lots_ev = None
    if args.tx_files:
        found, ntx = events_from_receipts(w3, m, tok, [Path(x) for x in args.tx_files.split(",")], lots)
        if lots is not None:
            lots_ev = {k: found[k] for k in (*LOT_EVENTS, "LotTransfer")}
        opened, proofs, claims, fees = found["EpochOpened"], found["ProofInscribed"], found["Claimed"], found["MiningFee"]
        mints = [t for t in found["Transfer"] if t.args["from"] == ZERO]
        print(f"  events read from {ntx} transaction receipts (no eth_getLogs)")
    else:
        opened = get_logs(ev(ml, "EpochOpened"), start, head, args.log_step)
        proofs = get_logs(ev(ml, "ProofInscribed"), start, head, args.log_step)
        claims = get_logs(ev(ml, "Claimed"), start, head, args.log_step)
        fees = get_logs(ev(ml, "MiningFee"), start, head, args.log_step) if cfg["feeBps"] else []
        mints = [t for t in get_logs(ev(tokl, "Transfer"), start, head, args.log_step) if t.args["from"] == ZERO]
        if lots is not None:
            # same log endpoints as the other events (the main RPC may not serve eth_getLogs)
            lotsl = [c.w3.eth.contract(lots.address, abi=lots.abi) for c in ml]
            lots_ev = {n: get_logs([getattr(c.events, n) for c in lotsl], start, head, args.log_step) for n in LOT_EVENTS}
            lots_ev["LotTransfer"] = get_logs([c.events.Transfer for c in lotsl], start, head, args.log_step)
    check_completeness(r, m, tok, opened, proofs, claims, mints, fees)
    stream = sorted(opened + proofs, key=lambda e: (e.blockNumber, e.logIndex))

    blocks: dict[int, dict] = {}

    def block(n: int) -> dict:
        if n not in blocks:
            blocks[n] = w3.eth.get_block(n)
        return blocks[n]

    entropy = b"\x00" * 32
    assigned = 0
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
            prev = challenge[last_opened] if last_opened is not None else keccak(encode(["bytes32", "uint256", "address"], [JOB_TAG if header_has_difficulty else JOB_TAG_V1, chain_id, addr]))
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
            if tiered:
                # Participation tier: the previous epoch's verified work counted up to this opening, per second.
                hr = total[last_opened] // cfg["epochLength"] if last_opened is not None and e == last_opened + 1 else 0
                r.ok(a.hashrate == hr, f"epoch {e}: logged hashrate {a.hashrate} != previous epoch's work rate {hr}")
                want_rw = min(tier_reward(e, hr), cfg["maxSupply"] - assigned)
                r.ok(a.reward == want_rw, f"epoch {e}: reward {a.reward} != tier {want_rw} for {hr} H/s (cap-trimmed)")
                assigned += a.reward
                reward_of[e] = a.reward
            challenge[e], min_diff[e], last_opened = a.challenge, a.minDifficulty, e
            continue

        # ProofInscribed
        e, d = a.epoch, a.difficulty
        tag = f"proof #{a.proofId}"
        r.ok(e in challenge, f"{tag}: epoch {e} was never opened")
        if e not in challenge:
            continue
        header = job_header(chain_id, addr, e, challenge[e], a.beneficiary, a.tipBps, d if header_has_difficulty else None)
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
    if tiered:
        for e, rw in reward_of.items():
            r.ok(f.epochState(e).call()[4] == rw, f"epoch {e}: stored reward differs from the EpochOpened event")
        r.ok(f.emissionAssigned().call() == assigned <= cfg["maxSupply"],
             f"emissionAssigned {f.emissionAssigned().call()} != recomputed {assigned} (cap {cfg['maxSupply']})")

    # -- claims and supply -------------------------------------------------------------------------
    claimed_pairs, per_epoch = set(), defaultdict(int)
    for c in claims:
        e, acct, amt = c.args.epoch, c.args.account, c.args.amount
        r.ok((e, acct) not in claimed_pairs, f"epoch {e} {acct}: claimed twice")
        claimed_pairs.add((e, acct))
        r.ok(block(c.blockNumber)["timestamp"] >= epoch_end(e) + cfg["submissionGrace"], f"epoch {e} {acct}: claimed before its window closed")
        share = reward(e) * work[(e, acct)] // total[e] if total[e] else 0
        fee = share * cfg["feeBps"] // 10_000
        r.ok(amt == share - fee, f"epoch {e} {acct}: claimed {amt}, expected {share - fee} (share {share} minus fee {fee})")
        paid = [x for x in fees if x.args.epoch == e and x.args.account == acct]
        if fee:
            r.ok(len(paid) == 1 and paid[0].args.fee == fee and paid[0].args.recipient == cfg["feeRecipient"]
                 and bytes(paid[0].transactionHash) == bytes(c.transactionHash),
                 f"epoch {e} {acct}: mining fee {fee} to {cfg['feeRecipient']} not paid exactly once in the claim transaction")
        else:
            r.ok(not paid, f"epoch {e} {acct}: unexpected MiningFee event")
        per_epoch[e] += share
    for e, s in per_epoch.items():
        r.ok(s <= reward(e), f"epoch {e}: claims {s} exceed the epoch reward {reward(e)}")
    minted = sum(t.args.value for t in mints)
    supply = tok.functions.totalSupply().call()
    fee_total = sum(x.args.fee for x in fees)
    r.ok(len(fees) == sum(1 for x in fees if (x.args.epoch, x.args.account) in claimed_pairs), "MiningFee event without a matching claim")
    r.ok(minted == sum(c.args.amount for c in claims) + fee_total, "mints that are not matched by Claimed and MiningFee events")
    r.ok(supply == minted and supply <= cap, f"total supply {supply} vs mints {minted}, cap {cap}")

    lot_summary = audit_lots(r, tok, lots, claims, mints, lots_ev, fees=fees, fee_recipient=cfg["feeRecipient"]) if lots is not None else None
    if lot_summary:
        print(f"  lots: {lot_summary}")
    print(f"audited {len(opened)} epochs opened, {len(proofs)} proofs, {len(claims)} claims, "
          f"mining fee {cfg['feeBps'] / 100:g}% ({Web3.from_wei(fee_total, 'ether')} to {cfg['feeRecipient']}); "
          f"supply {Web3.from_wei(supply, 'ether')} {tok.functions.symbol().call()} of cap {Web3.from_wei(cap, 'ether')}; {r.checks} checks")
    print("RESULT:", "OK - every proof, challenge, claim and mint independently re-derived" if not r.errors else f"{len(r.errors)} ERRORS")
    sys.exit(1 if r.errors else 0)


if __name__ == "__main__":
    main()
