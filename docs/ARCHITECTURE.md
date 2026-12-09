# ProofMint — Architecture and Feasibility Decisions

> This document records the original feasibility analysis and architecture. For what is implemented,
> tested and deployed today, see [STATUS.md](STATUS.md); for later decisions, see [DECISIONS.md](DECISIONS.md).

This document records the decisions behind the prototype, what has been measured, and where the
original brief needs redesign. Measurements were taken on 2026-12-08.

## 1. Verdict

**Feasible, with on-chain verification of every proof.** This is the strongest outcome we could
hope for. The key is to choose the PoW algorithm for its *verifier*, not only for its miner.

Measured so far:

| Question | Result |
|---|---|
| Does BSC expose the BLAKE2b precompile (EIP-152, `0x09`)? | **Yes.** Live `eth_call` on BSC mainnet and testnet returns the correct BLAKE2b("abc") digest. |
| Gas to verify one Autolykos v2 proof on-chain | **~959k gas** (`forge test`). A full `submit()` is ~1.10M gas for a miner's first proof in an epoch and ~0.98M after that. |
| Cost per proof at mainnet gas price (0.05 gwei observed) | ~0.000055 BNB. Assuming BNB = $600–1,000, that is about $0.03–0.06. |
| Does a ~1.1M-gas proof fit in a block? | Yes. BSC mainnet block gas limit was 80M when observed. |
| GPU miner produces correct work | **Yes.** It matches the Python reference and Ergo's official vector bit for bit. |
| GPU hashrate, prototype OpenCL kernel | **45.5 MH/s** on a GTX 1660 SUPER, with a 2 GiB table built in 3.4 s. |

## 2. Architecture

```
 ┌──────────────────┐  job: epoch, challenge, minDifficulty      ┌──────────────────────────┐
 │  ProofMint Miner │◄───────────── eth_call ────────────────────│      BNB Smart Chain     │
 │  GPU: table +    │                                            │ ┌──────────────────────┐ │
 │  nonce search    │── submit(epoch, beneficiary, tip, nonce, d)►│ │ ProofMining          │ │
 │  CPU: re-check   │   (gas paid by throwaway submitter key,     │ │  epochs + challenge  │ │
 │  NVML telemetry  │    or by a relayer/pool via tipBps)         │ │  Autolykos2 verifier │ │
 └──────────────────┘                                            │ │  work accounting     │ │
          ▲  address only — the miner never holds the           │ │  claim → mint        │ │
          │  beneficiary's private key                          │ └─────────┬────────────┘ │
 ┌────────┴─────────┐                                            │           │ mint (only)  │
 │ Pools / relayers │── submit on behalf of miners ─────────────►│ ┌─────────▼────────────┐ │
 │ (optional)       │                                            │ │ ProofToken (BEP-20)  │ │
 └──────────────────┘                                            │ │  hard cap, no admin  │ │
                                                                 │ └──────────────────────┘ │
 ┌──────────────────┐  ProofInscribed / EpochOpened / Claimed     │                          │
 │ Auditor, indexer │◄────────────── events ─────────────────────│                          │
 │ explorer, AI     │  re-verifies every proof independently      └──────────────────────────┘
 └──────────────────┘
```

**On-chain:** epoch clock, challenge generation, the full PoW check, duplicate protection, work
accounting, emission schedule, minting, supply cap. Nothing that affects issuance runs off-chain.

**Off-chain:** the search itself (GPU), job polling, the optional pool/relayer layer, indexing,
dashboards, the AI layer, and the marketplace UI.

### Trust assumptions

| Component | You must trust | You do not need to trust |
|---|---|---|
| Issuance | BSC validators (ordering, liveness, censorship resistance) and the contract code (immutable; not externally audited, see D-018) | The ProofMint team, any server, any pool |
| Solo mining | Your own miner build (open source, reproducible) | Anyone else |
| Pool mining | The pool, for its internal payout split, as in Bitcoin | The pool for issuance: it cannot mint or inflate |
| Relayers | Nothing: a relayer can only submit your proof unchanged, crediting you | — |

## 3. Key decisions and alternatives rejected

### 3.1 Algorithm: Autolykos v2 (unmodified)

| Candidate | GPU-oriented | Known ASIC/FPGA | On-chain verification on BSC | Decision |
|---|---|---|---|---|
| **Autolykos v2** | Yes, memory-bound table | No dominant ASIC known to us; re-check before mainnet | **~0.96M gas, direct**, using the BLAKE2b precompile | **Chosen** |
| ProgPoW / KawPoW | Yes, the strongest GPU fit | GPU-dominated | Needs a per-epoch DAG Merkle root (trusted or fraud-proven) and ProgPoW's random program in Solidity. Estimated several M gas, much more audit surface | Rejected for v1. Only viable with optimistic verification, which adds a trusted-watcher assumption |
| Ethash / Etchash | Yes | **ASICs widely deployed** | Same DAG problem | Rejected |
| Cuckoo Cycle (Cuckaroo family) | Yes | Cuckatoo has ASICs; Cuckaroo relied on forced 6-monthly tweaks | Moderate (~2–3M gas, estimated, SipHash in Yul) | Backup candidate |
| keccak256 (0xBitcoin / EIP-918) | No, compute-bound | FPGA/ASIC dominance is likely | ~100 gas | Rejected: not GPU-first |
| RandomX | No, CPU | — | Impractical | Rejected per brief |
| Custom algorithm | — | — | — | Rejected: we don't invent cryptography |

Honest caveats:

- **ASIC resistance is not guaranteed.** Autolykos v2 is memory-bandwidth-bound, like Ethash.
  Ethash ASICs eventually reached roughly 2–3× GPU efficiency, and the same could happen here.
  The table size `N` is a deployment parameter, so a future version can grow it.
- **Existing Ergo hashrate can mine ProofMint.** The algorithm is public, so optimized
  third-party miners (and rented hashpower) will appear within days and will likely beat our
  kernel. This is *not* a security problem: ProofMint's PoW does not secure a chain, so there is
  no 51% attack. It does mean "fair community mining" means *open to anyone at equal cost per
  hash*, not *small miners win*. Professional GPU farms will take a large share of emissions.

### 3.2 Verification: everything on-chain

| Option | Security | Cost | Decision |
|---|---|---|---|
| **A. Full on-chain verification of each proof** | Trustless (only BSC + code) | ~1.1M gas per proof | **v1** |
| B. Operator verifies off-chain, posts a Merkle root of rewards | Operator can inflate or steal; transparency only *detects* it | Cheapest | Rejected: a centralized mint with extra steps |
| C. Optimistic batches + fraud proofs | Needs ≥1 honest watcher and a challenge delay; fraud proofs still need on-chain verification | Low | Possible v2 for pools |
| D. ZK proof of many PoW solutions | Trustless | Proving memory-hard hashes is very expensive today | Research only |

Planned v2 extension (not built): **pool batch commitments with random sampling.** A pool commits
a Merkle root of `n` shares plus a bond. The contract later picks `k` random shares (via a future
blockhash) that must be revealed and verified on-chain; failure slashes the bond. Cheating is
unprofitable when `bond > reward / k`. This cuts gas for many small miners from `n` proofs to `k`.

### 3.3 Issuance: native contract issuance, inscription-style records

We **recommend against a BRC-20-style indexer protocol** on BSC. BRC-20 needs off-chain indexers
because Bitcoin has no smart contracts. On BSC that design would add indexer-consensus risk,
invisible balances in wallets, and no trustless escrow, and gain nothing. Instead:

- `$PROOF` is a plain, capped BEP-20 token whose only minter is `ProofMining`. It has no owner,
  pause, blacklist, transfer tax or proxy.
- Every accepted proof is a numbered, permanent on-chain record (`ProofInscribed`, `proofId` 1, 2,
  3, …) with all the data needed to re-verify it. These are the "inscriptions". Explorers and the
  auditor (`reference/audit.py`) re-derive everything from them.

### 3.4 Rewards: time-based epochs, pro-rata work, self-chosen difficulty

- Each epoch's reward is set when it opens, from the previous epoch's verified work (D-020: 500 / 2,000 /
  20,000 PROOF at 4.5 and 45 GH/s), capped at 21M in total. Verified work tracks real hashes only because
  the job header commits to the difficulty (job format v2, D-022).
- Pro-rata payouts within an epoch, with self-chosen difficulty, remove Bitcoin-style block races,
  orphaned solutions, and most of the need for pools.
- Small solo miners pay gas per proof. A single GPU making a few proofs per epoch spends a
  noticeable share of its income on gas. Pools, relayers (`tipBps`) and the v2 batch path exist
  for them.

## 4. Assumptions in the brief that need to change

1. **"No mandatory AMM liquidity."** We won't seed an AMM, but **anyone can create a PancakeSwap
   pool** for any BEP-20, and we must not add transfer restrictions to stop it (that is honeypot
   behaviour). Plan for an AMM pool appearing at launch. The P2P market then competes with it on
   fees and UX.
2. **"Maximum reward per miner."** It can't be enforced in permissionless PoW: one miner can use
   any number of addresses (Sybil). Drop it.
3. **"AI detects suspicious mining."** In this protocol a proof is either valid or invalid, and
   valid work earns its reward. AI must never be in the reward path. Its value is in pool
   operations, monitoring, support and analytics.
4. **"Accumulate revenue before token launch."** Every revenue line in the brief (pool fee,
   marketplace fee, API, premium miner) depends on `$PROOF` existing and having activity.
   Pre-launch revenue is realistically ~0 unless you sell rig-management software to existing
   miners, a market with incumbents (HiveOS, minerstat). Budget for equity, grants (e.g. BNB Chain
   builder programs) or founder capital for the first 12–24 months.
5. **Revenue scale.** Illustration: 0.5% of $50k/day marketplace volume = $250/day. A 1% pool fee
   on a 40% pool share of $20k/day emissions = $80/day (paid in `$PROOF`, so it moves with the
   price). That is well below the cost of a 6–8 person engineering team until the market is much
   larger. Treat revenue as upside, not as the funding plan.
6. **Sell pressure is structural.** Competitive miners spend close to the market value of
   emissions on electricity and hardware, and sell to cover it. Daily emission value needs real
   buyers. The brief has thin demand-side utility for `$PROOF`, and that, not the technology, is
   the project's main risk.
7. **Team / treasury allocation.** If any allocation exists, stream it per epoch from the
   contract (e.g. ≤5% of each epoch's emission to a public multisig) rather than premine it.
   Decided (D-017): a 2% mining fee on every claim goes to the treasury wallet, streamed per epoch,
   with no premine.
8. **Distribution reality.** Windows Defender and most antivirus products flag crypto miners as
   PUA. Shipping requires EV code signing, reproducible builds, signed releases, and vendor
   submissions. Fake "ProofMint miner" malware will appear, so publish hashes and signatures.
9. **Legal.** Running a marketplace front-end that takes fees, and issuing a token, have
   regulatory implications (e.g. MiCA in the EU, US securities and money-transmission questions).
   Get counsel before mainnet.

## 5. Security notes (implemented in v1)

| Threat | Mitigation |
|---|---|
| Fake / invalid proofs | Full Autolykos v2 check on-chain |
| Duplicate proofs | `spent[keccak(header, nonce)]`, checked before the expensive verification |
| Replay across chains or deployments | Header binds `chainId` and contract address |
| Front-running / proof theft | Header binds beneficiary, tip and difficulty; a copied proof pays the original miner at its own difficulty (tested). The tip goes to whoever lands the transaction |
| Precomputation | Challenge derived from previous challenge + hash chain of all accepted proofs |
| Difficulty manipulation | Difficulty is committed in the header before hashing (v2 jobs); the floor moves at most ×2 / ×½ per epoch |
| Reward inflation | Immutable minter, schedule bounded by cap, `ERC20Capped` as a second guard |
| Reentrancy | `submit` makes no external calls except the precompile; `claim` calls only our own token |
| Reorgs | BSC fast finality; miners read jobs at the `finalized` tag; grace window for submissions |
| Validator censorship | Grace window, any relayer can submit, private RPC submission (future) |
| Key theft by miner software | The miner needs only the beneficiary *address*. A throwaway submitter key pays gas. It never asks for seed phrases |
| Malicious miner updates | Open source, SHA-256 checksums on every release, no auto-update. Not yet: code signing, reproducible builds |

Still needed before mainnet: independent audits (contracts + miner), fuzz/invariant tests
(Foundry), formal review of the Yul verifier, a bug bounty, and an economic simulation.

## 6. Roadmap from here

| Next | Work |
|---|---|
| Phase 2 (in progress) | Optimized kernels (CUDA for NVIDIA; validate the OpenCL kernel on RX 6600/6800); multi-GPU; Rust or C++ host with code signing; Linux build; 24 h stability runs on RTX 2060/3060/4070/4090 |
| Phase 3 | Deploy to BSC testnet (needs a funded tBNB deployer); public dashboard and indexer; leaderboard from `ProofInscribed` |
| Phase 3b | Pool server (Stratum-compatible job distribution, PPLNS, public share logs); v2 sampled-batch settlement |
| Phase 4 | Marketplace: on-chain escrow limit orders, taker-selected fills, no unbounded matching loops, whitelisted quote tokens (USDT/USDC/WBNB), fee in quote token |
| Phase 5 | AI assistant / monitoring, outside the reward path |
| Phase 6 | Audits, economic simulation, tokenomics freeze, mainnet |
