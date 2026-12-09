# ProofMint — Implementation Status

Updated 2026-12-08. Legend:
- **Implemented**: code in this repository with automated tests passing locally.
- **Deployed**: live on a public network.
- **Proposed**: design document only.

Nothing in this repository has had an **external** security audit. The owner chose to launch before one
(docs/DECISIONS.md D-018). All mainnet contracts are verified on Sourcify (exact match).

## Smart contracts (`contracts/src`)

| Contract | Status | Tests | Public deployment |
|---|---|---|---|
| `lib/Autolykos2.sol` (on-chain PoW verifier) | Implemented | Ergo vector, 10 shared vectors, 201 random differential cases vs Python, verified on the BSC mainnet client | Used by the deployments below |
| `ProofMining.sol` (epochs, challenge, verification, claims) | Implemented | 24 security tests (Q1–Q10), 12 unit tests, 6 invariants, 6 launch-parameter tests | **BSC mainnet** `0x74eC26c1f524AbB1b0CAa635d86ba8D100F48961` (mining opens 2026-12-09 08:30 UTC). Earlier tPROOF test: `docs/MAINNET_TEST.md` |
| `ProofToken.sol` (capped BEP-20) | Implemented | covered above | **BSC mainnet** `0xa3136680759A14bc433857325A542428F9B4eE51` |
| `MiningLots.sol` (ERC-721 lots) | Implemented | 15 unit/fuzz tests, 4 invariants (backing, entitlement conservation, supply accounting, lot counters), lots end to end on anvil | **BSC mainnet** `0x2E7c3a6e624Cf6042A61Bb21Bb760dB1663927d8` |
| `ProofMarket.sol` (PROOF order book) | Implemented | 10 unit/fuzz tests | **BSC mainnet** `0xA2Cc4d143243Ee087Dc573f228c898f2b96d9F92` (site opens trading 2026-12-16) |
| `LotMarket.sol` (lot listings, any-lot bids) | Implemented | 8 unit/fuzz tests (+1 pool-payout-via-lots test in the same suite) | **BSC mainnet** `0x8a8F25f9E4b96F9ED2A5eBD1bB82C2e87E0eA303` |
| `Treasury.sol` (timelocked fee reserves) | Implemented | 2 tests | **BSC mainnet** `0x14beb6642143f488d4C0BFD802B578B010eFF276` |
| `PoolPayout.sol` (non-custodial pool payouts) | Implemented | 2 tests, plus lots pull, plus pool end to end on anvil | Not deployed (no official pool, D-019) |

Totals: 119 tests passing, 1 skipped, plus 1 opt-in FFI differential suite. Python: 169 tests plus the browser end-to-end test.

Marketplace security: 7 invariants (ProofMarket escrow = open orders, token conservation, buy-escrow
coverage; LotMarket escrowed lots = listings, bid escrow, conservation; Treasury reserve accounting) and 5
reentrancy/hostile-contract tests.

Static analysis: Slither, no High findings, 2 fixed, 35 triaged (STATIC_ANALYSIS.md). Gas per action: GAS.md.

Still owed: external audit (launched without it, D-018).

## Mining software (`miner/`)

| Component | Status |
|---|---|
| OpenCL backend (default, any vendor) | Implemented. 47.1–47.2 MH/s on a GTX 1660 SUPER (measured) |
| CUDA backend (NVIDIA, NVRTC) | Implemented and bit-exact with OpenCL. 39.38 MH/s (measured; slower than OpenCL, so not the default). 24-hour stability run: run 5 in progress. Runs 1–4 were interrupted (two local-chain exits; two pauses to free the GPU for launch rehearsals; 0 rejected proofs in any run before its interruption) |
| Multi-device (`--devices`) | Implemented. Tested with two workers on one GPU; **untested on two or more physical GPUs** |
| Memory pre-flight, telemetry, finalized-block job reads, background job refresh | Implemented, exercised on BSC mainnet (tPROOF) |
| Solo mining, claims, lots commands (`lots status/issue/withdraw/redeem`) | Implemented; lots commands tested against anvil |
| Pool client (`proofminer pool`) | Implemented; protocol tested with CPU clients; GPU pool run pending |
| Windows package (`tools/build_miner.py`) | Implemented: one-folder PyInstaller build (OpenCL only), first-run wizard, local gas wallet, auto-claim. Packaged exe tested end to end on a local chain (GTX 1660 SUPER). **Not code-signed** |
| Linux | Runs from source (docs/MINING.md); **not yet tested on Linux hardware** |

## Infrastructure

| Component | Status |
|---|---|
| Independent auditor (`reference/audit.py`) | Implemented. Re-derives proofs, challenges, claims, mints and lots (provenance, ownership, redemption, backing). Mutation-tested. Works from logs or receipts |
| Pool server (`pool/`) | Implemented; end-to-end test on anvil (shares, rejections, on-chain proofs, Merkle payouts, claims) |
| Indexer, public API, analytics, anomaly detection (`indexer/`) | Implemented; 10 integration tests against real chain activity (every returned tx verified on-chain), including the container entrypoint |
| AI mining assistant (`indexer/assistant.py`) | Implemented: Claude (`claude-opus-5-5`, server-side refusal fallback) when an API key is configured, rule-based otherwise; strips anything key-like from input; advisory only |
| Web application (`web/`) | Implemented: network overview with live epoch countdown, explorer (epochs, proofs, miners, lots), PROOF order book with routed market orders and limit orders, lot listings and bids, portfolio (claim, issue, withdraw, redeem, send lots), mining guide, estimator, assistant. Browser end-to-end test drives every write action through the UI and checks chain state; all pages checked for overflow at 1366 px and 375 px. Not yet tested with real wallet extensions (MetaMask, Rabby, Trust) |
| Hosting (`Dockerfile`, `railway.json`, `indexer/serve.py`) | Live on Railway (`proofmint-web`, volume at `/data`) against the mainnet contracts |

## Parameters

The launch parameters are verified against the contracts by `contracts/test/LaunchParameters.t.sol`:
- 21,000,000 cap; 1-hour epochs with 10-minute grace;
- epoch reward by the previous epoch's verified hashrate: 500 PROOF below 4.5 GH/s, 2,000 from 4.5 GH/s,
  20,000 from 45 GH/s (D-020); no halving, mining ends at the cap;
- 2% mining fee to the treasury owner (D-017);
- 10 PROOF lots.
