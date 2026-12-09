# ProofMint — Step 1 Security Review (mining protocol)

> **Correction (2026-12-09).** Q1 below concluded that a self-chosen difficulty cannot increase expected reward.
> That holds only if the difficulty is fixed before hashing, and the v1 job header did not commit to it
> (AUDIT_REPORT_2026-12-09, C-1/C-2). Fixed in job format v2 (D-022): the header now includes the difficulty.

Scope: `contracts/src/ProofMining.sol`, `contracts/src/lib/Autolykos2.sol`, `contracts/src/ProofToken.sol`,
`miner/proofminer/*` (including `kernels/autolykos2.cl`), `reference/audit.py`, `docs/ARCHITECTURE.md`,
`spec/PROTOCOL.md`. Baseline reviewed: commit `247eeab`. Date: 2026-12-08.

This is an internal review by the development team, not an independent audit. An external audit is still
required before mainnet (see "Residual risks").

## 1. Method

1. Wrote tests against the **unchanged** baseline for every question below. They confirmed two contract
   findings (F-1, F-3) and turned up a third (F-2) while I reviewed epoch-0 opening.
2. Fixed only what the tests showed. Each consensus change is recorded in [DECISIONS.md](DECISIONS.md)
   and in [spec/PROTOCOL.md](../spec/PROTOCOL.md).
3. Built cross-implementation evidence for the PoW function from four independent implementations.
4. Reviewed the audit script line by line, rewrote it, and mutation-tested the new version.

## 2. Answers to the ten review questions

| # | Question | Answer | Evidence |
|---|---|---|---|
| Q1 | Can miners manipulate difficulty? | **No effect on issuance; floor moves are bounded by real work.** Emission per epoch depends only on time. Every accepted proof has `d ≥ minDifficulty`, so `submissions × minDifficulty ≤ totalWork`, and the next floor is at most `max(totalWork / target, floor / 2, minDifficultyFloor)` and at most 2× the previous floor. Raising the floor requires real hashrate (which is rewarded anyway) plus gas; lowering it only allows more, smaller submissions. Reward per hash is independent of the declared `d`. | `testFuzz_Q1_floorBoundedByRealWork`, `test_Q1_issuanceIndependentOfDifficulty`, `test_Q1_difficultyOutOfRangeRejected`, `test_minDifficultyRetargetsWithinBounds` |
| Q2 | Duplicate or replayed proofs? | **No.** `spent[keccak(header, nonce)]` blocks resubmission, including at a different difficulty. The header binds chain id, contract address, epoch and challenge, so a proof can't be replayed on another chain, another deployment or another epoch. Duplicates are rejected before verification, using about 26k gas. | `test_Q2_*` (4 tests), `test_rejectsDuplicateSolution`, integration `test_contract_rejects_tampering_on_chain` |
| Q3 | Can rewards be claimed twice? | **No.** `claimed[epoch][account]` is set before minting. A duplicate epoch in `claimMany` reverts the whole call. Third-party claims always pay the account itself. | `test_Q3_*`, `invariant_claimsMatchProRataShare`, `invariant_supplyEqualsClaims` |
| Q4 | Can miners manipulate epoch accounting? | **No.** Unopened, skipped or future epochs can't be mined. Grace-window proofs are credited to their own epoch. Submissions stop exactly when claims start. Totals always equal the sum of per-account work. | `test_Q4_*`, `test_Q6_exactBoundaries`, `invariant_totalWorkEqualsSumOfAccounts` |
| Q5 | Can a miner submit proofs for another wallet? | **Only work that was mined for that wallet, which then pays that wallet.** The beneficiary and tip are inside the PoW header. A copied or front-run proof can't be redirected. Submitting it unchanged credits the original beneficiary; a relayer earns only the tip the miner bound into it. | `testFuzz_Q5_proofCannotBeRedirected`, `test_copiedSolutionCannotBeRedirected`, `test_relayerTipIsBoundIntoHeader` |
| Q6 | Epoch-boundary exploits? | **Two issues found and fixed (F-1, F-2).** Boundaries are exact: the last valid submission second is `end + grace − 1`, and claims open at `end + grace`. | `test_Q6_*` (4 tests) |
| Q7 | Can issuance exceed the supply limit? | **No.** The schedule sums to at most `2·R·H`, which is the token cap. Per-epoch claims are `floor(R·w/W)`, so they sum to at most `R`. `ERC20Capped` is a second guard, and the token's only minter is immutable. | `testFuzz_Q7_*`, `test_Q7_capCoversWholeSchedule`, `invariant_supplyWithinCap`, `invariant_epochClaimsWithinEpochReward` |
| Q8 | Can invalid or cheap proofs consume excessive resources? | **No.** Verification cost is constant (~0.96M gas) whatever the input, and the submitter pays it. Cheap checks (window, difficulty range, tip, duplicate) run first. There are no unbounded loops and no loops over `N`. `claimMany` is bounded by the caller's own list. Storage grows by one slot per accepted proof, which the submitter pays for. | `test_Q8_invalidProofCostIsBoundedAndPaidBySubmitter`, `test_Q2_rejectedDuplicateIsCheap` |
| Q9 | Are parameters deterministic and independently verifiable? | **Yes.** All parameters are immutable public getters. The new `EpochOpened` event includes entropy and the parent block hash, so the auditor re-derives every challenge, entropy step and difficulty retarget from raw events and block headers. | `test_Q9_parametersArePublicAndImmutable`, `reference/audit.py` (124 checks on the local GPU run) |
| Q10 | Is the BLAKE2 implementation exactly Autolykos v2? | **Yes, within Autolykos v2's 31-bit domain (F-3 now enforces it).** Four independent implementations agree on 10 shared vectors, including Ergo's official vector and edge cases. Solidity and Python agree on 201 random fuzzed inputs. The from-scratch JavaScript BLAKE2b matches OpenSSL at every block-boundary length. Live BSC mainnet and testnet `0x09` precompiles return correct BLAKE2b. | see §4 |

## 3. Findings

| ID | Severity | Component | Finding | Status |
|---|---|---|---|---|
| F-1 | Medium | ProofMining | The next epoch's challenge was `keccak(prevChallenge, entropy, epoch)`, which can be computed from state that exists before the epoch opens. Whoever made the last entropy-changing submission could start mining the next epoch early, by up to the gap between their proof and the opening. On a quiet network that could be most of an epoch. | **Fixed:** the challenge now also mixes `blockhash(block.number − 1)` at opening. Proven by `test_Q6_nextChallengeUnpredictableBeforeOpening` (failed on baseline, passes now). |
| F-2 | Low | ProofMining | No fair-launch start. Epoch 0 opened in the constructor, so mining began the moment the deployer chose, with a challenge derived from the deployment block. | **Fixed:** `Config.startTime`. Nothing can be opened or mined before it, and epoch 0 is opened by the first transaction after it, with block-hash entropy. `test_Q6_fairLaunchStartTime`, `test_Q6_lateFirstOpenSkipsEarlierEpochs`. |
| F-3 | Low | ProofMining | `tableSize` and `epoch` were accepted outside Autolykos v2's specified 31-bit range, which Ergo's tests don't cover. `uint32(epoch)` would also silently truncate. A tiny `tableSize` removes memory-hardness. | **Fixed:** `2^16 ≤ tableSize ≤ 2^31−1` at deployment, and `epoch ≤ 2^31−1` at submission. `test_Q10_*` (failed on baseline, passes now). |
| F-4 | Medium | reference/audit.py | The auditor trusted logged challenges. It didn't check the difficulty floor, submission window, claim timing, per-epoch claim totals or non-claim mints. It fetched logs in one unbounded request, which public BSC RPCs reject. Its only hash implementation was the one the miner also uses. | **Fixed:** rewritten to re-derive everything from raw events and block headers, with chunked logs and an optional independent JavaScript hit check. **Mutation-tested:** it fails on a wrong hit function, a wrong header, a wrong challenge rule, and a config mismatch (`tests/test_integration_audit.py`). |
| F-5 | Medium | miner/engine | The NVIDIA driver didn't return a large table's VRAM until its OpenCL context was destroyed, so the second ≥2.1 GiB table in a process failed. | **Fixed:** `destroy()` releases buffers and the context, and table construction retries with reallocation and backoff. |
| F-6 | Low | miner | `openEpoch` and `submit` were sent from two threads with the same key, so nonce collisions were possible. Proofs were sent even after their window had closed, wasting gas. Jobs weren't read at a finality-safe tag on BSC. An RPC error crashed the mining loop. | **Fixed:** a send lock, a stale-window check, the `finalized` tag by default on chains 56/97, and RPC errors handled in the loop. |
| F-7 | Info | environment | On this workstation, Windows commit charge reached 0.2 GB free. Large other processes, plus an orphaned miner, caused GPU and host allocation failures (OpenCL `-4`, OpenBLAS). Tables of 2.5 GiB or more fail to allocate here even with memory free. | Documented. Keeps the protocol at N = 2^26 (2 GiB). Miner preflight checks are a remaining task. |

## 4. Cross-implementation evidence for Autolykos v2

| Implementation | BLAKE2b source | Ergo vector | 10 shared vectors | Other |
|---|---|---|---|---|
| Python `reference/autolykos2.py` | CPython `hashlib` (BLAKE2 reference C) | ✅ | ✅ (generator) | — |
| JavaScript `tools/js-verifier` | written from RFC 7693, BigInt | ✅ | ✅ | BLAKE2b-512 matches OpenSSL at 13 lengths × 4 random inputs; RFC 7693 "abc" |
| Solidity `Autolykos2.sol` | EIP-152 precompile (revm in tests; BSC live checked) | ✅ | ✅ | 201/201 random differential fuzz vs Python (`PROOFMINT_FFI=true forge test --ffi`) |
| OpenCL `autolykos2.cl` | written from RFC 7693, GPU | ✅ | ✅ | 66 table elements + 64 hits vs Python on every table build |

Shared vectors (`vectors/autolykos2.json`) cover: Ergo mainnet height 614400; N = 2^16; prime N; N = 2^20+7;
height 0 and 2^31−1; nonce 0, 2^63 and 2^64−1; all-zero and all-0xFF messages; and the devnet table.

## 5. Test inventory (all passing)

| Suite | Count | Kind |
|---|---|---|
| `Autolykos2.t.sol` | 2 | unit (Ergo vector, gas) |
| `Autolykos2Vectors.t.sol` | 1 + 1 | shared vectors; FFI differential fuzz (opt-in) |
| `ProofMining.t.sol` | 12 | unit / negative |
| `ProofMiningSecurity.t.sol` | 22 | Q1–Q10 unit, fuzz, negative |
| `ProofMiningInvariant.t.sol` | 6 invariants | 24 runs × 40 calls, plus a non-vacuity check |
| `reference/test_autolykos2.py` | 2 | Ergo vectors |
| `tests/test_integration_audit.py` | 7 | real anvil node, CPU mining, relaying, claims, auditor + 4 mutations, on-chain tamper rejection |
| `tools/js-verifier/verify-vectors.mjs` | 10 + 53 | vectors, BLAKE2b vs OpenSSL |
| `proofminer selftest --vectors` | 10 | GPU vs vectors |

## 6. Measured on the local chain after hardening (GTX 1660 SUPER)

The GPU found 8 proofs over 4 epochs for 2 beneficiaries, with 0 rejected and 0 stale. Claims minted
149.999999999999999999 PROOF (3 rewarded epochs × 50, with 1 wei of rounding dust). The auditor passed
all 124 checks, and the JavaScript cross-check recomputed all 8 hits.

| Transaction | Gas used (local) |
|---|---|
| `submit` (first proof of an account in an epoch) | 1,089,533 – 1,123,733 |
| `submit` (repeat) | 1,038,233 – 1,055,345 |
| `openEpoch` | 99,872 – 106,524 |
| `claimMany` (2 epochs) | 118,417 – 135,517 |
| deployment (ProofMining + ProofToken) | 2,913,259 |

## 7. Residual risks (not fixed by design or out of scope)

- **Not audited.** The Yul verifier and the accounting need professional review and formal checks before mainnet.
- **Validator influence.** BSC validators order transactions and can censor near window edges; the grace
  window and permissionless relaying mitigate this. The producer of the parent block learns the challenge
  about one block early, which gives a negligible head start.
- **Tips can be front-run by design.** Any submitter of a tipped proof earns the tip.
- **Emission of never-opened epochs is never minted.** This is intentional, but must be communicated.
- **ASIC/FPGA development for Autolykos v2** is possible in principle. No absolute resistance is claimed.
- **`spent` storage grows forever**, one slot per accepted proof.
- **No upgrade path.** A bug found after deployment means a redeploy and migration, not a patch.
