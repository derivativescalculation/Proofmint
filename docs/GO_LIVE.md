# ProofMint — Go-Live Checklist

Updated 2026-12-09. Owners: **Dev** = engineering in this repository · **Owner** = project owner's decision
or action · **External** = third party. Status: ✅ done · 🔄 in progress · ⬜ to do.

Go-live means the real, immutable $PROOF contracts on BNB Smart Chain mainnet, with a public miner, web app
and API. The owner chose to launch before Phase D (external audit), D-018; Phase D remains open.

---

## Phase A — Core protocol (engineering)

| # | Item | Owner | Status |
|---|---|---|---|
| A1 | Autolykos v2 reference, on-chain verifier and GPU kernels, bit-exact across 5 implementations | Dev | ✅ |
| A2 | ProofMining hardening (F-1 challenge entropy, F-2 fair-launch start, F-3 domain bounds) | Dev | ✅ |
| A3 | Mining lots (ERC-721, backed, redeem once, direct withdrawal, provenance) | Dev | ✅ |
| A4 | Independent auditor incl. lot reconstruction, mutation-tested | Dev | ✅ |
| A5 | Launch parameters verified in tests (21M cap, 1 h epochs, participation tiers 500 / 2,000 / 20,000 per epoch, 2% mining fee) | Dev | ✅ |
| A6 | Bounded BSC mainnet test run (tPROOF): 31 proofs, replay/duplicate tests, audit OK | Dev | ✅ |
| A7 | Marketplace invariant suites: ProofMarket escrow conservation, LotMarket escrow/ownership, Treasury reserve accounting | Dev | ✅ (7 invariants, non-vacuous baselines) |
| A8 | Hostile-token and reentrancy tests for markets (fee-on-transfer and callback tokens are rejected by the whitelist; ERC-721 receiver reentrancy) | Dev | ✅ (5 tests) |
| A9 | Static analysis (Slither) and coverage report; fix or document every finding | Dev | ✅ (no High; 2 fixed, 35 triaged; docs/STATIC_ANALYSIS.md) |
| A10 | Gas snapshot for every user action (submit, claim, issue, redeem, withdraw, list, buy, bid, sell) | Dev | ✅ (docs/GAS.md) |
| A11 | Full-system rehearsal on a local BSC mainnet fork with the exact launch configuration: deploy → mine (GPU) → claim → lots → marketplace → pool → indexer/API/web → audit | Dev | ✅ 29 checks, 9 GPU proofs (deployments/56-launch-rehearsal-v3.json), audit OK (`tools/launch_rehearsal.py`); pool not included (E4) |
| A12 | Final lot size | **Owner** | ✅ 10 PROOF (deployed) |

## Phase B — Miner and infrastructure

| # | Item | Owner | Status |
|---|---|---|---|
| B1 | OpenCL miner (default), CUDA backend, multi-device, pre-flight, telemetry | Dev | ✅ |
| B2 | CUDA 24-hour stability run (`deployments/stability/`) | Dev | 🔄 run 5 started 2026-12-09 02:46 UTC. Runs 1–4 were interrupted: two local-chain exits, then pauses for the launch rehearsals. Run 4 had 9 h 36 m with 168 accepted and 0 rejected |
| B3 | Pool server and client, Merkle payouts (local tests) | Dev | ✅ |
| B4 | GPU pool run (real GPU workers against the pool server) | Dev | ⬜ (after B2 frees the GPU) |
| B5 | Indexer + public API + analytics/anomaly detection: test and commit | Dev | ✅ (10 integration tests against real chain activity) |
| B6 | AI mining assistant (Claude API with rule-based fallback; never in the reward path) | Dev | ✅ (rule fallback tested; live Claude answers need E5) |
| B7 | Windows miner package (PyInstaller), SHA-256 checksums, reproducible build script | Dev | ✅ `tools/build_miner.py`; first-run wizard, auto-claim; packaged exe tested end to end on a local chain (GTX 1660 SUPER: proofs accepted, auto-claim paid out, key never printed) |
| B8 | Linux miner instructions and tests (OpenCL/CUDA) | Dev | 🔄 instructions in docs/MINING.md; not yet run on Linux hardware |
| B9 | Code-signing certificate for the Windows miner (antivirus false positives) | **Owner** | ⬜ |
| B10 | Hardware validation: RTX 2060/3060/4070/4090, RX 6600/6800, two or more GPUs in one rig | **Owner** (hardware) / Dev | ⬜ |

## Phase C — Web application and user documentation

| # | Item | Owner | Status |
|---|---|---|---|
| C1 | Web app: dashboard, network stats, proof/epoch explorer, miner pages, reward history | Dev | ✅ |
| C2 | Web app: wallet connect (BSC), account overview, claims, lots (issue/withdraw/redeem/transfer) | Dev | ✅ (browser E2E with an injected test wallet; real wallet extensions still to test, C7) |
| C3 | Web app: marketplace (PROOF order book, lot listings, any-lot bids, cancel, history) | Dev | ✅ |
| C4 | Web app: miner download and setup guide, profitability estimator, assistant panel | Dev | ✅ (download links to the GitHub release) |
| C5 | User guides: mining, pools, lots, marketplace, wallet safety, FAQ, risk disclosures | Dev | ✅ docs/MINING.md, Mine page FAQ, Risks page |
| C6 | Terms of use and privacy notice (legal text) | **Owner** + legal | ⬜ |
| C7 | Manual pass with real wallets (MetaMask, Rabby, Trust/WalletConnect) on BSC testnet or a fork | Dev + Owner | ⬜ |

## Phase D — Security (open; launched without it, D-018)

| # | Item | Owner | Status |
|---|---|---|---|
| D1 | External smart-contract audit (ProofMining, Autolykos2, ProofToken, MiningLots, ProofMarket, LotMarket, Treasury, PoolPayout) | **Owner** engages **External** | ⬜ launched without it (owner decision D-018) |
| D2 | Independent review of the miner and proof verification (GPU kernels, reference, auditor) | **External** | ⬜ |
| D3 | Fix audit findings, re-test, auditor sign-off on the final commit | Dev + External | ⬜ |
| D4 | Bug bounty program (scope, rewards, disclosure policy) | **Owner** | ⬜ |
| D5 | Legal review: token issuance, marketplace fees, jurisdictions/geo-restrictions | **Owner** + legal | ⬜ |

## Phase E — Launch preparation

| # | Item | Owner | Status |
|---|---|---|---|
| E1 | Treasury owner | **Owner** | ✅ hot wallet 0x2309…7bb6 (owner's choice; a Safe was recommended) |
| E2 | Launch deployer: fresh hardware-wallet or Safe-controlled key (not the `.env` test key), funded with ~0.02 BNB | **Owner** | ✅ not used: the deployer is the hot wallet 0x2309…7bb6 at the owner's request (D-018) |
| E3 | Hosting on **Railway** (decided): one service runs indexer + API + web (`Dockerfile`, `railway.json`, docs/DEPLOY_RAILWAY.md); domain; production RPC with log access (paid provider) | **Owner** (domain, paid RPC) / Dev | ✅ live on Railway at https://proofmint.io (custom domain, HTTPS; Railway address still works) on the launch contracts (`PROOFMINT_SYSTEM_FILE=deployments/56-system.json`, verified 2026-12-09); paid RPC pending |
| E4 | Official pool | **Owner** | ✅ not offered: no team-funded gas (D-019); pools and relayers are permissionless |
| E5 | `ANTHROPIC_API_KEY` and spending limit for the assistant (optional; rule-based fallback otherwise) | **Owner** | ⬜ |
| E6 | Source verification on BscScan (API key) / Sourcify for every contract | Dev | ✅ Sourcify exact match for all 6 (`tools/verify_sources.py`); BscScan badge needs a BscScan API key |
| E7 | Release tag of the audited commit; signed miner release on GitHub | Dev | 🔄 v1.0.6 released with SHA-256 checksums; not code-signed (B9) |
| E8 | Announcement: contract addresses, mining start time (2026-12-09 08:30:00 UTC, D-023), docs, risk disclosures | **Owner** | ⬜ |

## Phase F — Launch and first 72 hours

| # | Item | Owner | Status |
|---|---|---|---|
| F1 | `deploy_system.py --preset mainnet-launch --launch --confirm-chain 56 --treasury-owner <wallet>`; on-chain bytecode verified | Dev + Owner (signs) | ✅ 2026-12-09 07:33 UTC, block 138299426 (v4: job format v2, D-022; mining opens at once, D-023). Replaces retired v1, v2 and v3; Sourcify exact match; live verification OK (deployments/56-live-verification.json) |
| F2 | Publish addresses; indexer, API, web and pool go live; monitoring on | Dev | ✅ addresses in README, site live on the launch contracts, `tools/launch_watch.py`; no official pool (E4) |
| F3 | At start time (2026-12-09 08:30:00 UTC): first epoch opened, first proofs accepted, independent audit run | Dev | ⬜ |
| F4 | After epoch 0 settles: first claims, lot issuance and redemption verified on mainnet | Dev | ⬜ |
| F5 | Daily independent audit for the first 2 weeks; anomaly alerts reviewed | Dev | ⬜ |
| F6 | Incident runbook ready (RPC outage, pool outage, miner bug, contract issue: contracts are immutable, so the response is communication plus, if needed, a migration plan) | Dev + Owner | ✅ docs/RUNBOOK.md, tools/launch_watch.py |

---

## What the owner needs to provide (summary)

1. Final lot size (A12).
2. Audit firm engagement and budget (D1, D2), legal review (D5), bug bounty (D4).
3. Treasury multisig address (E1) and a launch deployer key on a hardware wallet (E2).
4. Domain, the Railway project, and a paid BSC RPC with log access (E3).
5. ~~Official pool decision and host (E4).~~ Not offered (D-019).
6. Optional `ANTHROPIC_API_KEY` (E5) and a code-signing certificate (B9).
7. Launch date and announcement (E8).
