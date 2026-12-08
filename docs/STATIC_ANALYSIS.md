# Static analysis (Slither 0.11.6)

Run: `slither contracts --filter-paths "lib/|test/" --exclude-dependencies` (57 contracts, 102 detectors).
Raw output: `deployments/slither.json` (before fixes), `deployments/slither-after.json` (after fixes).

**No High-severity findings.** First run: 37 results. Two were fixed; the remaining 35 are triaged below.

| Detector | Impact | Count | Location | Triage |
|---|---|---|---|---|
| missing-zero-check | Low | 1 | `PoolPayout` constructor `operator_` | **Fixed**: reverts with `ZeroOperator`. |
| reentrancy-benign | Low | 1 | `LotMarket.list` wrote the listing after `transferFrom` | **Fixed**: effects first; the transfer reverts the whole call if the caller may not move the lot (it was already `nonReentrant`). |
| divide-before-multiply | Medium | 1 | `LotMarket.sellToBid` | Intended: the fee is computed per lot (identical to a single purchase) and multiplied by the number of lots; seller proceeds + fees = escrow exactly (bid-escrow invariant). |
| incorrect-equality | Medium | 4 | `ProofMining` `challenge == 0`, `current == last`, `total == 0` | False positive: sentinel and state comparisons, not balance equality. |
| uninitialized-local | Medium | 2 | `ProofMarket.buy/sell` `fees` | False positive: Solidity zero-initializes locals. |
| unused-return | Medium | 2 | `ProofMarket` `EnumerableSet.add/remove` | Safe: ids are unique (`nextOrderId++`) and removal only follows a `contains` check. |
| calls-loop | Low | 4 | `ProofMining.claimMany`, `LotMarket.sellToBid` | Calls go only to the deployment's own token/lots contracts or the configured lot collection; loops are bounded by caller input. |
| reentrancy-events | Low | 1 | `ProofMining.claim` | Event after calls to its own token and MiningLots (trusted, no callbacks). |
| timestamp | Low | 19 | epochs, expiries, timelock | By design: epochs and expiries are time-based. Validator timestamp skew is bounded and analysed in SECURITY_REVIEW.md (Q6). |
| costly-loop | Info | 2 | `MiningLots.redeemMany` | Expected storage writes per redeemed lot; bounded by the caller's list. |

Static analysis complements, and does not replace, the external audit required before launch.
