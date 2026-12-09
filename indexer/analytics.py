"""Mining analytics and anomaly detection over indexed events.

Deterministic statistics with stated thresholds. Everything here is advisory monitoring: nothing feeds
back into consensus, proof validity or rewards.
"""
from __future__ import annotations

import json
import math
import statistics
import threading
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


class EpochStats:
    """`epoch_stats` kept up to date incrementally: each call reads only the events stored since the last call
    (rowids only grow; the indexer never deletes). Returns the same structure as `epoch_stats`.

    The returned dict is shared between request threads and must be treated as read-only. Updates are
    copy-on-write (a new top-level dict, new entries for touched epochs), so a reader never sees a half update."""

    def __init__(self, epoch_length: int):
        self.epoch_length = epoch_length
        self.stats: dict[int, dict] = {}
        self.rowid = 0
        self.lock = threading.Lock()

    @staticmethod
    def version(db) -> int:
        return db.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0]

    def get(self, db) -> dict[int, dict]:
        top = self.version(db)
        if top <= self.rowid:
            return self.stats
        with self.lock:
            if top <= self.rowid:
                return self.stats
            new, touched = dict(self.stats), {}

            def entry(ep):
                if ep not in touched:
                    old = new.get(ep)
                    touched[ep] = new[ep] = ({**old, "miners": dict(old["miners"])} if old
                                             else {"work": 0, "proofs": 0, "miners": {}})
                return touched[ep]

            for name, block, tx, args in db.execute(
                    "SELECT name, block, tx, args FROM events WHERE rowid > ? AND rowid <= ? AND contract='mining' "
                    "AND name IN ('ProofInscribed', 'EpochOpened') ORDER BY block, log_index", (self.rowid, top)):
                a = json.loads(args)
                e = entry(a["epoch"])
                if name == "ProofInscribed":
                    d = int(a["difficulty"])
                    e["work"] += d
                    e["proofs"] += 1
                    e["miners"][a["beneficiary"]] = e["miners"].get(a["beneficiary"], 0) + d
                else:
                    e["opened"] = {"block": block, "tx": tx, "minDifficulty": a["minDifficulty"]}
            for e in touched.values():
                e["hashrate_est"] = e["work"] / self.epoch_length
            self.stats, self.rowid = new, top
            return new


def anomalies(db, epoch_length: int, stats: dict | None = None) -> dict:
    alerts = []
    stats = epoch_stats(db, epoch_length) if stats is None else stats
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


EXAMPLE_NETWORK_HS = 4.5e9  # first launch reward tier; used for the example when no tiers are configured
ASSUMPTIONS = "excludes electricity and hardware; not guaranteed"


def tier_reward(hashrate_hs: float, base_reward: float, tiers: list[tuple[float, float]]) -> float:
    """Epoch reward the contract assigns after an epoch with `hashrate_hs` verified hashes per second
    (`ProofMining.tierReward`): the highest tier whose threshold is reached, else the base reward."""
    reward = base_reward
    for threshold, r in tiers:
        if hashrate_hs >= threshold:
            reward = r
    return reward


def profitability(hashrate_mhs: float, power_w: float, kwh_usd: float, proof_usd: float, network_hs: float,
                  epoch_reward: float, epoch_seconds: int, submissions_per_epoch: float, gas_per_submit: int,
                  gas_price_gwei: float, bnb_usd: float, fee_bps: int = 0,
                  tiers: list[tuple[float, float]] | None = None, base_reward: float | None = None) -> dict:
    """Daily estimate assuming the rest of the network stays at `network_hs` hashes per second. Not a guarantee.

    `fee_bps` is the protocol mining fee taken from every claim (miners receive the rest). With participation
    tiers (`tiers` = [(threshold H/s, reward PROOF)], `base_reward` below the first), the reward is the tier the
    network reaches with this miner added. Without network data there is no honest per-day figure (the share
    would be 100%), so `estimate_available` is false, the per-day fields are null and `example` shows the
    figures for a network at the first tier threshold instead."""
    tiers = sorted(tiers or [])
    mine = hashrate_mhs * 1e6
    epochs_day = 86400 / epoch_seconds
    net_fee = 1 - fee_bps / 10_000
    gas_day = submissions_per_epoch * epochs_day * gas_per_submit * gas_price_gwei * 1e-9 * bnb_usd
    power_day = power_w * 24 / 1000 * kwh_usd
    base = epoch_reward if base_reward is None else base_reward

    def figures(network):
        total = network + mine
        share = mine / total if total > 0 else 0.0
        reward = tier_reward(total, base, tiers) if tiers else epoch_reward
        return share, reward, reward * epochs_day * share * net_fee

    available = bool(network_hs) and math.isfinite(network_hs) and network_hs > 0
    out = {"network_hashrate": network_hs if available else 0, "mining_fee_bps": fee_bps,
           "electricity_usd_per_day": power_day, "gas_usd_per_day": gas_day,
           "estimate_available": available, "example": None,
           "assumptions": ASSUMPTIONS if not power_day else "excludes hardware; not guaranteed",
           "note": "Estimate only. Network hashrate, PROOF price and gas change; past rewards do not predict future rewards."}
    if available:
        share, reward, proof_day = figures(network_hs)
        revenue = proof_day * proof_usd
        out.update({"share_of_network": share, "epoch_reward": reward, "proof_per_day": proof_day,
                    "revenue_usd_per_day": revenue, "profit_usd_per_day": revenue - power_day - gas_day,
                    "break_even_proof_usd": (power_day + gas_day) / proof_day if proof_day else None})
    else:
        example_net = tiers[0][0] if tiers else EXAMPLE_NETWORK_HS
        share, reward, proof_day = figures(example_net)
        out.update({"share_of_network": None, "epoch_reward": None, "proof_per_day": None, "revenue_usd_per_day": None,
                    "profit_usd_per_day": None, "break_even_proof_usd": None,
                    "example": {"network_hashrate": example_net, "share_of_network": share, "epoch_reward": reward,
                                "proof_per_day": proof_day,
                                "note": f"Example only: assumes the rest of the network mines at {example_net / 1e9:g} GH/s "
                                        "(the first reward tier). There is no network hashrate measurement yet."}})
    return out
