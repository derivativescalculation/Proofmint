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
