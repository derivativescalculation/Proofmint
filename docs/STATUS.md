# ProofMint — Implementation Status

Updated 2026-12-08. Legend:
- **Implemented**: code in this repository with automated tests passing locally.
- **Deployed**: live on a public network.
- **Proposed**: design document only.

Nothing in this repository has had an **external** security audit. A real $PROOF launch requires one,
together with an independent review of the miner and proof verification.

## Smart contracts (`contracts/src`)

| Contract | Status | Tests | Public deployment |
|---|---|---|---|
| `lib/Autolykos2.sol` (on-chain PoW verifier) | Implemented | Ergo vector, 10 shared vectors, 201 random differential cases vs Python, verified on the BSC mainnet client | Used by the deployments below |
| `ProofMining.sol` (epochs, challenge, verification, claims) | Implemented | 24 security tests (Q1–Q10), 12 unit tests, 6 invariants, 6 launch-parameter tests | **BSC mainnet test deployment of an earlier version (tPROOF, no lots)**: `0xe3D5…1DD0` (see `docs/MAINNET_TEST.md`). The current version, with lots, is not deployed anywhere public. |
| `ProofToken.sol` (capped BEP-20) | Implemented | covered above | tPROOF test token only |
| `MiningLots.sol` (ERC-721 lots) | Implemented | 15 unit/fuzz tests, 4 invariants (backing, entitlement conservation, supply accounting, lot counters), lots end to end on anvil | Not deployed |
| `ProofMarket.sol` (PROOF order book) | Implemented | 10 unit/fuzz tests | Not deployed |
| `LotMarket.sol` (lot listings, any-lot bids) | Implemented | 8 unit/fuzz tests (+1 pool-payout-via-lots test in the same suite) | Not deployed |
| `Treasury.sol` (timelocked fee reserves) | Implemented | 2 tests | Not deployed |
| `PoolPayout.sol` (non-custodial pool payouts) | Implemented | 2 tests, plus lots pull, plus pool end to end on anvil | Not deployed |

Totals: 105 tests passing in 16 suites, plus 1 opt-in FFI differential suite.

Marketplace security: 7 invariants (ProofMarket escrow = open orders, token conservation, buy-escrow
coverage; LotMarket escrowed lots = listings, bid escrow, conservation; Treasury reserve accounting) and 5
reentrancy/hostile-contract tests.

Static analysis: Slither, no High findings, 2 fixed, 35 triaged (STATIC_ANALYSIS.md). Gas per action: GAS.md.

Still owed before mainnet: external audit.

## Mining software (`miner/`)

| Component | Status |
|---|---|
| OpenCL backend (default, any vendor) | Implemented. 47.1–47.2 MH/s on a GTX 1660 SUPER (measured) |
| CUDA backend (NVIDIA, NVRTC) | Implemented and bit-exact with OpenCL. 39.38 MH/s (measured; slower than OpenCL, so not the default). 24-hour stability run: runs 1 and 2 were interrupted when the local test chain (anvil) exited (2 h 01 m with 254 proofs accepted, and 6 min with 14 accepted; 0 rejected before each outage; the miner kept running and retried); run 3 in progress |
| Multi-device (`--devices`) | Implemented. Tested with two workers on one GPU; **untested on two or more physical GPUs** |
| Memory pre-flight, telemetry, finalized-block job reads, background job refresh | Implemented, exercised on BSC mainnet (tPROOF) |
| Solo mining, claims, lots commands (`lots status/issue/withdraw/redeem`) | Implemented; lots commands tested against anvil |
| Pool client (`proofminer pool`) | Implemented; protocol tested with CPU clients; GPU pool run pending |
| Downloadable signed binary | **Not done** (needs packaging, the NVRTC redistribution decision, and code signing) |

## Infrastructure

| Component | Status |
|---|---|
| Independent auditor (`reference/audit.py`) | Implemented. Re-derives proofs, challenges, claims, mints and lots (provenance, ownership, redemption, backing). Mutation-tested. Works from logs or receipts |
| Pool server (`pool/`) | Implemented; end-to-end test on anvil (shares, rejections, on-chain proofs, Merkle payouts, claims) |
| Indexer, public API, analytics, anomaly detection (`indexer/`) | Implemented; 10 integration tests against real chain activity (every returned tx verified on-chain), including the container entrypoint |
| AI mining assistant (`indexer/assistant.py`) | Implemented: Claude (`claude-opus-5-5`, server-side refusal fallback) when an API key is configured, rule-based otherwise; strips anything key-like from input; advisory only |
| Web application (`web/`) | Implemented: network overview with live epoch countdown, explorer (epochs, proofs, miners, lots), PROOF order book with routed market orders and limit orders, lot listings and bids, portfolio (claim, issue, withdraw, redeem, send lots), mining guide, estimator, assistant. Browser end-to-end test drives every write action through the UI and checks chain state; all pages checked for overflow at 1366 px and 375 px. Not yet tested with real wallet extensions (MetaMask, Rabby, Trust) |
| Hosting (`Dockerfile`, `railway.json`, `indexer/serve.py`) | Container built and run locally against a chain with the full system; Railway deployment not yet created |

## Parameters

The documented launch parameters are verified against the contracts by `contracts/test/LaunchParameters.t.sol`:
- 21,000,000 cap;
- 1-hour epochs with 10-minute grace;
- 300 PROOF per epoch, halving every 35,000 epochs;
- 2,629,800 PROOF in the first year if every epoch is mined;
- 20,999,999.99999999999937 PROOF total mintable.

The **10 PROOF lot size is a placeholder**, to be finalized with the tokenomics.
