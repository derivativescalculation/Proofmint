# Architecture Decision Log

Each consensus-relevant or architectural change is recorded here with its reason. Newest last.

## D-001 · Autolykos v2, unmodified, as the PoW function (2026-12-08)
GPU-oriented and memory-bound, with mature miners. It is verifiable on BSC for ~0.96M gas through
the EIP-152 BLAKE2b precompile, and needs no trusted data such as a DAG root. ProgPoW/KawPoW were
rejected for v1 because on-chain verification needs DAG Merkle proofs and a trusted or fraud-proven
root. See ARCHITECTURE.md §3.1.

## D-002 · Full on-chain verification of every proof (2026-12-08)
No operator, pool or server can mint. This is affordable at ~1.1M gas per submission. Optimistic
or sampled batch settlement is deferred: sampling from block hashes can be ground by validators that
also mine, so it needs unbiasable randomness (e.g. a VRF) first.

## D-003 · Time-based epochs, pro-rata work, miner-chosen difficulty (2026-12-08)
Issuance is independent of hashrate and difficulty. There are no block races, and reward per hash is
the same for any declared difficulty.

## D-004 · Native contract issuance; events are the "inscriptions" (2026-12-08)
Plain capped BEP-20 with an immutable minter. No BRC-20-style indexer consensus.

## D-005 · Parent block hash in every epoch challenge (2026-12-08, Step 1, finding F-1)
**Change:** `challenge = keccak256(abi.encode(prevChallenge, entropy, epoch, blockhash(block.number − 1)))`.
**Why:** without the block hash, the challenge could be computed before the epoch opened, so the last
submitter could mine the next epoch early.
**Trade-off:** if the opening block is reorganized, the challenge changes. On BSC miners therefore read
jobs at the `finalized` tag (fast finality, a few seconds), which the miner now does by default on
chains 56 and 97.
**Event change:** `EpochOpened` now carries `entropy` and `parentBlockHash` so audits can re-derive it.

## D-006 · Fair-launch `startTime`, lazy opening of the first epoch (2026-12-08, Step 1, finding F-2)
**Change:** `Config.startTime` (0 = at deployment, otherwise must be in the future). `genesis = startTime`.
Before it, `openEpoch`, `submit` and `currentEpoch` revert with `NotStarted`. The first transaction
after it opens the current epoch with block-hash entropy. A late first opening skips earlier epochs,
which are never minted.
**Why:** the address, source and start time can be published before anyone can mine, and the deployer
gets no head start.

## D-007 · Autolykos v2 domain bounds (2026-12-08, Step 1, finding F-3)
**Change:** `2^16 ≤ tableSize ≤ 2^31 − 1` at deployment, and `epoch ≤ 2^31 − 1` at submission.
**Why:** Ergo defines N and h as 31-bit Java `Int`s, and nothing outside that range has reference test
coverage. A tiny table would also remove memory-hardness.

## D-008 · Table size N = 2^26 (2 GiB) for testnet (2026-12-08)
It fits 4 GB+ GPUs. On the test workstation (GTX 1660 SUPER 6 GB, Windows), allocations of 2.5 GiB
or more failed even with memory free, while 2 GiB was reliable. Revisit with measurements on the
RTX 20/30/40 series and on Linux before any mainnet choice.

## D-009 · Marketplace, pool-payout and treasury contracts parked (2026-12-08)
These were drafted before the plan was reordered. They are kept unreviewed on branch
`park/step6-contracts` and are out of scope until the mining protocol is validated on BSC testnet (Step 6).

## D-010 · Token identity as a deployment parameter (2026-12-08, Step 2)
**Change:** `Config.tokenName` / `Config.tokenSymbol` are passed to `ProofToken`, and the EIP-712 permit
domain uses the name. Empty values are rejected. This is not consensus-relevant: proof validity, rewards
and supply are unchanged.
**Why:** test deployments on mainnet must never be mistakable for $PROOF.

## D-011 · Bounded mainnet test instead of testnet (2026-12-08, owner's decision)
"ProofMint Test" / tPROOF, cap 2 tPROOF, halving every epoch, 0.01 BNB spend cap. The deploy tool accepts
only the `mainnet-test` preset on chain 56. There is no $PROOF launch preset until tokenomics and an
external audit are complete. Result: passed, 0.00206 BNB spent (MAINNET_TEST.md).

## D-012 · Miner reads jobs at a resolved block number, in a background thread (2026-12-08)
Public BSC endpoints reject the literal `finalized` tag in `eth_call`, and a synchronous refresh over
public RPC stalled the GPU (22–31 s per refresh). Jobs are refreshed by `JobWatcher` at the finalized
block number, with fallback to slightly earlier blocks.

## D-013 · Receipt-based audit with completeness proof (2026-12-08)
Free public BSC endpoints cannot serve a deployment's log history: rate limits, 25-block windows, "latest
250 blocks only", or `eth_getLogs` disabled. The auditor can instead read events from the receipts of
known transactions and prove completeness from `proofCount`, every epoch's challenge and submission count,
and total supply. Any unrecorded third-party proof or claim makes it fail. A production indexer
(Step 5) should use an archive or log-indexing provider.

## D-014 · Mining lots implemented (2026-12-08)
Approach A from MINING_LOTS_PROPOSAL.md: fixed-size ERC-721 lots issued from verified, epoch-settled PROOF
entitlement (never raw hashes), fully backed by PROOF held in MiningLots. Remainders carry forward; direct
PROOF withdrawal is optional; redemption burns the lot. Lot size: 1% of one epoch's emission in tests,
10 PROOF as the launch placeholder (later made final: GO_LIVE A12).

## D-015 · External audit required before any real $PROOF launch (2026-12-08)
This supersedes the earlier instruction to launch without an audit. Required first: an external smart
contract audit, an independent review of the miner and proof verification, and supply, reward, lot-backing
and marketplace test suites. The existing mainnet tPROOF test deployments stay untouched.

## D-016 · Scope: no launchpad, no additional tokens (2026-12-08)
ProofMint stays focused on Autolykos v2 GPU mining, on-chain proof verification, $PROOF with a fixed
emission schedule, ERC-721 mining lots with redemption and direct withdrawal, and the native P2P
marketplace. A permissionless asset launchpad was considered and is out of scope.

## D-017 · 2% mining fee to the treasury wallet (2026-12-08)
Owner decision. Every claimed mining reward pays 2% (`feeBps = 200`) to the treasury wallet
`0x23092ad06aFA77eb3e49fBfF9eFc15e364FF7bb6`, minted as PROOF in the same transaction as the claim.
Miners receive 98%. The fee rate and recipient are immutable, and the contract rejects any rate above
10%. Emission and the cap are unchanged. The auditor re-derives every fee (`MiningFee` events) and
treats any other mint as an error. This supersedes "100% mining" (README, ARCHITECTURE §7).

## D-018 · Launch before the external audit (2026-12-08)
Owner decision ("make it real, go live to public"). This supersedes D-015's gate. Launched with the
internal review, 112 forge tests (119 after D-022) (unit, fuzz, invariant, reentrancy; 1 opt-in FFI suite skipped by default), Slither triage, the independent
auditor, a 24-hour-class GPU stability programme, the bounded tPROOF mainnet run, and a full-system
rehearsal on a BSC mainnet fork (`tools/launch_rehearsal.py`, `deployments/56-launch-rehearsal.json`).
The site states plainly that the contracts are unaudited. The treasury owner and the deployer are the
same hot wallet, at the owner's request (a Safe was recommended). An external audit remains open as D1.

## D-019 · No team-funded gas; no official pool (2026-12-08)
Owner decision. The project does not pay gas for miners. Solo miners pay the BNB gas for their own proofs
(about 1.1M gas each). They can lower the cost by submitting fewer, higher-difficulty proofs
(`--submissions-per-epoch`). Pools and relayers are permissionless: anyone may run `pool/` with `PoolPayout`,
or submit proofs for miners in exchange for a tip (`tipBps`), funding gas from their own fee.

## D-020 · Participation-tiered emission, no halving (2026-12-08)
Owner decision: emission should follow participation, and mining may end early if many miners join. Each hourly
epoch's reward is set when the epoch opens, from the previous epoch's verified network hashrate:
- 500 PROOF below 4.5 GH/s;
- 2,000 PROOF from 4.5 GH/s;
- 20,000 PROOF from 45 GH/s.

The owner proposed the tiers by miner count (1–100, 100–1,000, 1,000–10,000). Miner count is not measurable
on-chain: wallets are free (one GPU can appear as 1,000 miners) and pools merge many miners into one address.
The tiers therefore use verified hashrate, mapped at about 45 MH/s per GPU. There is no halving. The 21M cap
stays, and emission stops when it is reached. Duration at a constant tier:
- about 4.8 years at 500 PROOF/hour;
- about 437 days at 2,000;
- about 43 days at 20,000.

This replaces the first launch deployment (block 138181164). That deployment is immutable and cannot be
disabled, so it is marked as retired everywhere addresses are published.

## D-021 · Marketplace opens 7 days after mining starts (website gate) (2026-12-08)
Owner decision. The official site opens trading on `genesis + 7 days` (2026-12-18 02:39:20 UTC for v2; 2026-12-16 08:30:00 UTC for the live v4 deployment, D-023) and shows a
countdown until then (`marketOpensAt` in the deployment record; `PROOFMINT_MARKET_OPENS_AT` overrides it).
The market contracts themselves have no time gate and no admin, and PROOF is transferable once mined: direct
contract calls or third-party venues are possible earlier. The owner chose this over a token-level transfer
lock, which would have required another redeploy.

## D-022 · Job header commits to the difficulty; v3 redeploy, v2 retired (2026-12-09)

**Finding.** The internal audit of 2026-12-09 (AUDIT_REPORT_2026-12-09.md, C-1 and C-2) found that the v1 job header did
not include the difficulty, which the contract credits as work:

- **Post-hoc difficulty.** A miner could hash first and then declare the largest difficulty the hit allowed. In a test
  with identical hashing, the honest miner earned 67.3 PROOF and the post-hoc miner 432.7.
- **Tier manipulation.** One lucky proof could lift the previous epoch's measured hashrate across a reward tier.
- **Front-running.** Anyone could copy a pending proof and resubmit it at the minimum difficulty, spending its key and
  leaving the victim credited at the floor.

**Decision (owner).** Fix it and redeploy before mining opens:

- The job header (format v2, tag `ProofMint.v2.job`) now commits to the difficulty. A solution is valid for exactly
  the difficulty chosen before hashing.
- The miner and pool fix their difficulty per epoch.
- Autolykos v2, the GPU kernels, the emission tiers, the fee, the cap and the lot size are unchanged.
- The v2 deployment (ProofMining `0xB641f0Dc5bb0672843F9e4a24fcf5827944D16CC`, token `0x4E189932E1415b6C6280a1071a11DB06604c8842`)
  is retired. Like v1, it is immutable and still opens at its own start time, so it is announced as not ProofMint.
- New mining start: 2026-12-13 02:39:20 UTC (superseded by D-023: 2026-12-09 08:30:00 UTC). The website market gate stays at 7 days after mining starts (D-021).
- The miner release moves to 1.0.1, which speaks only the v2 job format.

## D-023 · Mining starts on deployment day (2026-12-09)

The owner chose to open mining at once instead of 48 hours after deployment. The start time is a constructor
argument, so this meant one more deployment of the same code (job format v2):

- v4: ProofMining `0x74eC26c1f524AbB1b0CAa635d86ba8D100F48961`, PROOF `0xa3136680759A14bc433857325A542428F9B4eE51`.
- Mining opens 2026-12-09 08:30:00 UTC. The website market gate opens 7 days later (2026-12-16 08:30 UTC).
- v3 (ProofMining `0x16D3Ff46e0F4E86D0f9Fe83565218173Fcb2D94C`, token `0xeC9b781D0975A9c578E8409Aa22707fd8ae2a5F5`) was deployed about two hours earlier and never
  announced. Like v1 and v2, it is immutable and is listed as retired.

