"""Mining analytics and anomaly detection over indexed events.

Deterministic statistics with stated thresholds. Everything here is advisory monitoring: nothing feeds
back into consensus, proof validity or rewards.
"""
from __future__ import annotations

import json
import statistics
from collections import defaultdict

# Thresholds (documented in the API response so alerts can be judged by readers)
HASHRATE_JUMP = 3.0          # epoch hashrate vs trailing median (x or 1/x)
CONCENTRATION = 0.5          # one beneficiary's share of an epoch's work
SPOOF_BLOCKS = 20            # order cancelled within this many blocks of placement
SPOOF_SIZE_MULT = 10.0       # ... and at least this many times the median order size
PRICE_OUTLIER = 5.0          # trade price vs median of recent trades (x or 1/x)


def rows(db, contract, name):
    for block, log_index, tx, ts, args in db.execute(
            "SELECT block, log_index, tx, ts, args FROM events WHERE contract=? AND name=? ORDER BY block, log_index",
            (contract, name)):
        yield {"block": block, "logIndex": log_index, "tx": tx, "ts": ts, **json.loads(args)}


def epoch_stats(db, epoch_length: int) -> dict[int, dict]:
    out: dict[int, dict] = defaultdict(lambda: {"work": 0, "proofs": 0, "miners": defaultdict(int)})
    for p in rows(db, "mining", "ProofInscribed"):
        e = out[p["epoch"]]
        d = int(p["difficulty"])
        e["work"] += d
        e["proofs"] += 1
        e["miners"][p["beneficiary"]] += d
    for e in rows(db, "mining", "EpochOpened"):
        out[e["epoch"]]["opened"] = {"block": e["block"], "tx": e["tx"], "minDifficulty": e["minDifficulty"]}
    for k, v in out.items():
        v["hashrate_est"] = v["work"] / epoch_length  # expected hashes per proof = difficulty
    return dict(out)


def anomalies(db, epoch_length: int) -> dict:
    alerts = []
    stats = epoch_stats(db, epoch_length)
    epochs = sorted(stats)
    rates = []
    for e in epochs:
        s = stats[e]
        if rates:
            med = statistics.median(rates[-24:])
            if med > 0 and s["hashrate_est"] > 0 and (s["hashrate_est"] / med > HASHRATE_JUMP or med / s["hashrate_est"] > HASHRATE_JUMP):
                alerts.append({"type": "hashrate_jump", "epoch": e, "hashrate": s["hashrate_est"], "trailing_median": med})
        if s["work"]:
            top, w = max(s["miners"].items(), key=lambda kv: kv[1])
            share = w / s["work"]
            if share > CONCENTRATION and len(s["miners"]) > 1:
                alerts.append({"type": "work_concentration", "epoch": e, "beneficiary": top, "share": round(share, 4)})
            rates.append(s["hashrate_est"])
        elif "opened" in s:
            alerts.append({"type": "empty_epoch", "epoch": e, "note": "opened with no proofs; its emission is never minted"})

    orders = {o["id"]: o for o in rows(db, "market", "OrderPlaced")}
    sizes = [int(o["amount"]) for o in orders.values()]
    med_size = statistics.median(sizes) if sizes else 0
    for c in rows(db, "market", "OrderClosed"):
        o = orders.get(c["id"])
        if o and c.get("cancelled") and c["block"] - o["block"] <= SPOOF_BLOCKS and med_size and int(o["amount"]) >= SPOOF_SIZE_MULT * med_size:
            alerts.append({"type": "possible_spoofing", "order": c["id"], "maker": o["maker"], "amount": o["amount"],
                           "lived_blocks": c["block"] - o["block"], "tx": c["tx"]})
    trades = list(rows(db, "market", "Trade"))
    pairs = defaultdict(list)
    prices = []
    for t in trades:
        amt = int(t["amount"])
        if amt:
            prices.append(int(t["quoteAmount"]) / amt)
        pairs[frozenset((t["maker"], t["taker"]))].append(t)
    for pair, ts in pairs.items():
        dirs = {(t["maker"], t["taker"]) for t in ts}
        if len(pair) == 2 and len(dirs) == 2 and len(ts) >= 4:
            alerts.append({"type": "possible_wash_trading", "accounts": sorted(pair), "trades": len(ts),
                           "note": "repeated trades in both directions between the same two accounts"})
    if len(prices) >= 5:
        for t in trades[-50:]:
            amt = int(t["amount"])
            if not amt:
                continue
            med = statistics.median(prices[-100:])
            p = int(t["quoteAmount"]) / amt
            if med and (p / med > PRICE_OUTLIER or med / p > PRICE_OUTLIER):
                alerts.append({"type": "price_outlier", "order": t["id"], "price": p, "median": med, "tx": t["tx"]})
    return {"alerts": alerts, "thresholds": {"hashrate_jump_x": HASHRATE_JUMP, "work_concentration": CONCENTRATION,
                                             "spoof_blocks": SPOOF_BLOCKS, "spoof_size_x_median": SPOOF_SIZE_MULT,
                                             "price_outlier_x": PRICE_OUTLIER},
            "note": "Statistical monitoring only. Alerts are not accusations and never affect proofs or rewards."}


def profitability(hashrate_mhs: float, power_w: float, kwh_usd: float, proof_usd: float, network_hs: float,
                  epoch_reward: float, epoch_seconds: int, submissions_per_epoch: float, gas_per_submit: int,
                  gas_price_gwei: float, bnb_usd: float, fee_bps: int = 0) -> dict:
    """Daily estimate assuming the network hashrate stays at `network_hs`. Not a guarantee of anything.
    `fee_bps` is the protocol mining fee taken from every claim (miners receive the rest)."""
    mine = hashrate_mhs * 1e6
    share = mine / (network_hs + mine) if network_hs + mine > 0 else 0
    epochs_day = 86400 / epoch_seconds
    proof_day = epoch_reward * epochs_day * share * (1 - fee_bps / 10_000)
    gas_day = submissions_per_epoch * epochs_day * gas_per_submit * gas_price_gwei * 1e-9 * bnb_usd
    power_day = power_w * 24 / 1000 * kwh_usd
    revenue = proof_day * proof_usd
    cost = power_day + gas_day
    return {"share_of_network": share, "network_hashrate": network_hs, "mining_fee_bps": fee_bps,
            "break_even_proof_usd": cost / proof_day if proof_day else None,
            "proof_per_day": proof_day, "revenue_usd_per_day": revenue,
            "electricity_usd_per_day": power_day, "gas_usd_per_day": gas_day, "profit_usd_per_day": revenue - power_day - gas_day,
            "note": "Estimate only. Network hashrate, PROOF price and gas change; past rewards do not predict future rewards."}
