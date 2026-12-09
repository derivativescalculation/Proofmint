# GPU Mining Lots — Design (approved) and Implementation Notes

> **Historical document.** Superseded by the deployed system. Current state: README.md, docs/STATUS.md,
> docs/DECISIONS.md (D-017 to D-022). Statements below about deployment status, lot size or launch
> readiness describe the time of writing.

Status: **approved (Approach A) and implemented in the contracts; tested locally; not deployed; not externally
audited.** Approved 2026-12-08. The design below is kept as approved. Implementation notes are in §6.

## 1. Review of what exists today (unchanged by this proposal)

| Component | Behaviour relevant to lots |
|---|---|
| `ProofMining.submit` | Verifies Autolykos v2 on-chain, rejects duplicates (`spent[keccak(header, nonce)]`), and credits `d` units of work to `workOf[epoch][beneficiary]` (tip to the relayer). |
| Difficulty | The miner chooses `d ≥ minDifficulty[epoch]`. The floor only limits transaction count. Reward per hash is independent of `d`. |
| Emission | **Time-based**: `epochReward(e) = R >> (e / H)`, independent of hashrate. Token cap = `2·R·H`. |
| `ProofMining.claim(epoch, account)` | After the epoch window closes: `amount = floor(epochReward · workOf / totalWork)`, `claimed[e][a] = true`, `token.mint(account, amount)`. This is the **only** mint path. |
| `ProofToken` | Capped BEP-20 whose only minter (immutable) is ProofMining. |
| Audit | `reference/audit.py` re-derives every proof, challenge, claim and mint, with completeness proven against on-chain counters. |
| Deployments | Mainnet tPROOF test deployment `0xe3D5…1DD0` is immutable and stays as-is. **$PROOF has not launched**, so lots can be included in the launch contracts without migrating holders. |

**Key fact for the design:** the PROOF a miner has earned is only known exactly *after* an epoch closes,
because it depends on everyone's work in that epoch (`w / W`). A miner's raw work alone does not
determine their PROOF.

## 2. The two approaches

### A. Fixed-reward lots (each lot = a fixed `L` PROOF; verified work decides when a miner earns one)

There are two ways to measure the threshold:

- **A-raw: threshold in raw work (hashes / difficulty units).** *Not viable.* If one lot unlocks per `T`
  units of work at a fixed `L` PROOF, issuance becomes proportional to network hashrate instead of time.
  More GPUs then issue PROOF faster and exhaust the cap early, which replaces the time-based emission
  schedule (a tokenomics and consensus change). Re-targeting `T` to fix that re-creates the epoch
  accounting we already have, with worse rounding and race effects.
- **A-entitlement: threshold in verified entitlement.** Work is converted to PROOF by the *existing*
  epoch rule. That entitlement accumulates per miner, and every time it reaches `L` the miner gets one
  lot. Any remainder carries over to the next epoch. The emission schedule, difficulty and verification
  are untouched.

### B. Work-based lots (each lot's entitlement = the PROOF its underlying work earned)

The natural form is one lot per (epoch, miner) claim, worth `floor(R_e · w / W_e)`. Every lot has a
different value.

### Comparison

| Criterion | A-entitlement (fixed `L`) | B (variable value) |
|---|---|---|
| **GPU fairness** | Same as today: reward is proportional to verified work. Small miners accumulate exact entitlement across epochs until they reach `L`. Nothing is lost to rounding beyond today's per-epoch floor. | Same proportionality, but a small miner gets many tiny "dust" lots, one per epoch, each costing a mint. |
| **Mining pools** | Pools receive whole, equal lots. They are easy to count, split and transfer, and a pool can redeem and pay PROOF. | Pools receive one odd-valued lot per epoch, which is awkward to split or distribute. |
| **Reward accounting** | Existing claim, plus one per-miner `progress` balance. Lots × `L` + progress = Σ claims (auditable). | Simplest: lot = claim. |
| **Supply limit** | Lots are minted only from credited entitlement, which is itself bounded by the time-based schedule and the cap. Fully backed (see §4). | Same bound. |
| **Gas** | One mint per `L` of entitlement. `L` sets the lot count, so it can be tuned. | One mint per (epoch, miner) regardless of size. With 1-hour epochs, that is up to 24 mints per miner per day, mostly dust. |
| **Marketplace** | Lots are worth the same, so there can be a real order book: "buy any lot at ≤ p", depth, comparable prices. | Each lot must be priced individually, so there is no depth and liquidity is poor. |
| **Change to the existing system** | Claim routing only; no change to mining, verification, difficulty or emission. | Same. |

### Recommendation: **A-entitlement**

Each lot is a fixed `L` PROOF, issued when the miner's **verified, epoch-settled** entitlement reaches `L`.
Verified GPU work decides *when* a miner earns a lot, through the existing reward rule, and every lot is
worth the same. That keeps lots tradeable as a market, keeps fairness and the supply schedule identical
to today, and costs a predictable amount of gas per lot. **A-raw is rejected** because it would silently
replace the emission schedule.

## 3. ERC-721 or ERC-1155

| Requirement | ERC-721 | ERC-1155 |
|---|---|---|
| Unique ID per lot | Native. | Only with one id per lot (amount 1). Then it is effectively ERC-721 with weaker tooling. |
| "Not another fungible token" | Each lot is a distinct receipt with provenance. | One shared id for all lots would be a **second fungible token** (a wrapped PROOF). That violates the requirement. |
| Single redemption | Burn on redeem; ids are never reused. | Same. |
| Wallets, BscScan, marketplace escrow | Universal support; simple `transferFrom` escrow. | Weaker support for unique items; batch hooks add complexity. |
| Gas | Higher per mint. Bounded by choosing `L`. | Cheaper batch mints. Lost the moment ids must be unique. |

**Recommendation: ERC-721.** It is the only option that gives unique IDs without creating a second
fungible token. Its extra gas per mint is controlled by the lot size.

## 4. Proposed design

### 4.1 Contracts

**`ProofMining`: one change, in the claim path only.** Submit, verification, epochs, difficulty,
emission, events and storage are unchanged.

- `Config` gains `uint256 lotSize`.
  - `lotSize == 0` keeps today's behaviour exactly (claims mint PROOF to the account). All existing tests
    still apply.
  - `lotSize > 0` makes the constructor deploy `MiningLots` (as it already deploys `ProofToken`), so the
    wiring is immutable with no admin.
- `claim(epoch, account)`: same checks, same `amount` and same `Claimed` event. In lots mode it mints
  `amount` PROOF **to `MiningLots`** and calls `MiningLots.credit(account, amount, epoch)`.
- Nothing else changes, so the token cap, `claimed[e][a]` (no double reward) and `spent` (no duplicate
  proof) protections all carry over.

**`MiningLots` (new, ERC-721 "ProofMint Mining Lot", symbol `PMLOT`).**

```
lotSize                    immutable, PROOF per lot (18 decimals)
mining                     immutable, the only caller of credit()
progress[account]          credited entitlement not yet issued as lots
credited[account]          cumulative entitlement ever credited (provenance index)
lot[id] = { miner, issuedAtEpoch, entitlementStart }   // lot covers [start, start + lotSize) of the miner's stream
nextId, outstanding

credit(account, amount, epoch)   onlyMining: progress += amount; credited += amount; emit Credited
issueLots(account, maxLots)      anyone: mints min(progress / lotSize, maxLots) lots to `account` (bounded loop)
redeem(id)                       owner only: burn, transfer lotSize PROOF to owner; emit Redeemed
withdrawRemainder(account)?      DECISION 2 below
```

Invariants (to be enforced by invariant tests and checked by the auditor):

1. `PROOF.balanceOf(MiningLots) == outstanding · lotSize + Σ progress`, i.e. **every lot is fully
   backed** by PROOF already minted under the existing cap.
2. `Σ issued lots · lotSize + Σ progress + Σ withdrawn == Σ Claimed amounts`, so lots cannot exceed
   verified entitlement.
3. Lot ids are sequential and never reused. Redemption burns the lot, so it can happen only once.
4. The only way a lot comes into existence is `issueLots`, from `progress`, which only `credit`
   increases, and only from a verified claim. **No arbitrary minting.**

The PROOF backing a lot is minted at claim time, inside the existing schedule, and held by `MiningLots`.
The alternative, minting on redemption, would turn lots into unbacked IOUs and needs extra cap
bookkeeping, so it is not recommended.

**Provenance (lots represent real GPU work).** A lot `[entitlementStart, +L)` maps onto the miner's
`Credited` stream. Each credit maps to a `Claimed` event, and each claim to the miner's `ProofInscribed`
proofs in that epoch. The auditor can therefore trace every lot back to verified Autolykos v2 proofs.

**Marketplace (Step 6, still not started).** Extend the parked `ProofMarket`, or add `LotMarket`:

- escrowed **lot listings** (list, buy, cancel; ERC-721 held in escrow);
- **standing bids for "any lot"** (`buy any lot ≤ p`), which equal-value lots make possible;
- the same whitelisted quote tokens, taker fee and treasury as the PROOF order book.

### 4.2 Off-chain components

| Component | Change |
|---|---|
| Miner (`proofminer claim`) | `claim` credits entitlement, then `issue-lots`; add `redeem <id>` and a lots summary. Mining and proof submission are unchanged. |
| `reference/audit.py` | Add lot checks: invariants 1–4, provenance of every lot, a single redemption per lot, and the solvency of `MiningLots`. |
| `tools/deploy.py`, presets | `lotSize` parameter. Mainnet presets must set it explicitly. |
| Tests | Unit, fuzz and invariant tests for `MiningLots` (backing, cap, unique ids, no double issue/redeem, transfer, provenance). The existing tests run in `lotSize == 0` mode, plus a parallel suite in lots mode. |
| Docs | PROTOCOL.md (claim → lots), SECURITY_REVIEW addendum, DECISIONS (D-014). |
| Existing mainnet test deployment | Untouched. Lots arrive in a new deployment. Old records stay auditable. |

### 4.3 Gas (estimates, to be measured before any decision is final)

| Action | Estimate |
|---|---|
| claim in lots mode | today's ~118k–136k + ~30k–45k for `credit` |
| issue one lot (ERC-721 mint + 2 provenance slots) | ~90k–120k |
| redeem one lot | ~45k–65k |
| transfer | ~35k–55k |

At 0.05 gwei and $450/BNB, issuing one lot ≈ $0.002–0.003. The number of lots is set by `L`: for
example, `L = R/100` caps issuance at about 100 lots per epoch network-wide.

## 5. Decisions needed from you

1. **Lot size `L`.** This belongs with the tokenomics. For testing I would use a placeholder such as
   `L = epochReward / 100`.
2. **Remainder below `L`.** Either allow `withdrawRemainder` (pays the sub-lot remainder in PROOF; my
   recommendation, so small miners never strand earned rewards when emissions end), or lots only (the
   remainder waits until it reaches `L`).
3. **Direct PROOF claims.** Either lots only (your stated intent), or keep an optional
   `claimAndRedeem` convenience for miners and pools who want PROOF (costs extra gas; same accounting).
4. **Order of work.** Either finish Step 3 (CUDA) first and do lots next, or switch now. In both cases
   the lot marketplace stays in Step 6.

## 6. Implementation notes (2026-12-08)

**Owner's decisions:**
1. Lot size: **1% of one epoch's emission for testing**. The launch configuration uses **10 PROOF as a
   documentation placeholder**. The final lot size is a fixed PROOF amount, to be set with the tokenomics.
2. Remainder: withdrawable as PROOF, carried forward across epochs until then.
3. Direct PROOF: available as an alternative to lots.

**What is implemented:**

| Item | Where | Matches the design |
|---|---|---|
| `Config.lotSize` (0 keeps the original behaviour) | `ProofMining.sol` | yes |
| Claim mints the reward to MiningLots, then credits the account | `ProofMining.claim` | yes. Submission, verification, difficulty and emission are unchanged. |
| ERC-721 "ProofMint Mining Lot" (PMLOT), fully backed | `MiningLots.sol` | yes |
| `issueLots(maxLots)`: owner converts whole multiples of `lotSize` | `MiningLots.sol` | yes. Bounded loop; the owner decides, not third parties. |
| `withdraw(amount, to)`: any part of the unissued entitlement as PROOF | `MiningLots.sol` | **One function covers both the "direct PROOF" option and the remainder withdrawal** (the proposal named a separate `withdrawRemainder`). |
| `redeem` / `redeemMany`: burn and pay `lotSize` to the owner, once | `MiningLots.sol` | yes |
| Provenance (`lotInfo`: miner, issuance time, entitlement offset) | `MiningLots.sol` | yes; survives redemption |
| Lot marketplace: escrowed listings plus "any lot" bids | `LotMarket.sol` | yes (§4.1) |
| Pools paid through lots | `PoolPayout.pullFromLots` | yes (§4.2) |
| Auditor reconstruction | `reference/audit.py` → `audit_lots` | yes. Rebuilds entitlement streams, issuance and provenance, ownership, single redemption, withdrawals, counters and full backing. Fails when any event is withheld (tested). |

**Tests:**
- 15 unit/fuzz tests (`MiningLots.t.sol`);
- 4 invariants over random mining/claim/issue/withdraw/transfer/redeem sequences (`MiningLotsInvariant.t.sol`): full backing, entitlement conservation, supply = circulating + backing, lot counters;
- lots end to end on a local node with the auditor in log and receipt modes (`tests/test_integration_lots.py`);
- lot-market and pool-payout tests.

**Not yet done:**
- mainnet gas measurements for lot actions;
- external audit;
- a final lot size.
