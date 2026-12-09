# ProofMint launch-readiness checklist

> Point-in-time report on the v2 deployment, which was retired before mining opened. Current contracts and dates: README.md.

Audit of 2026-12-09, commit `2323cea`; the live site runs `32de667`. Details and evidence are in `AUDIT_REPORT_2026-12-09.md`.

Statuses:
- **PASS**: verified.
- **FAIL**: verified defect.
- **PARTIAL**.
- **NOT IMPLEMENTED**.
- **UNVERIFIED**.
- **NOT TESTED (APPROVAL REQUIRED)**.

**Overall: NOT READY.** The blockers are C-1/C-2 (contract redeploy), U-1, B-1 to B-4, W-1, W-2, D-1/D-2, and real-wallet testing.

## Protocol and contracts

| Item | Status | Evidence |
|---|---|---|
| Autolykos v2 hit matches Ergo (official vector) | PASS | `pytest reference`; forge Ergo vector; JS verifier 10/10 |
| On-chain verifier matches reference | PASS | 10 shared vectors; 65-run FFI differential fuzz |
| Proof binds chain, contract, epoch, challenge, beneficiary, tip | PASS | `ProofMining._jobHeader` |
| **Proof binds the credited difficulty** | **FAIL (C-1)** | PoC: post-hoc miner earns 6.4× for the same hashing |
| **Pending proofs cannot be downgraded by others** | **FAIL (C-2)** | PoC: credit 4,096 → 16 |
| Tier emission tracks real hashrate | FAIL (C-1) | Credited work can be inflated by one lucky proof |
| Replay, duplicate, stale and skipped-epoch rejection | PASS | `test_Q2_*`, `test_Q4_*`, `test_Q6_*`, `test_Q10_*` |
| Supply cap and fee conservation | PASS | I1–I3 tests; `ProofToken.cap()` = 21M |
| No double claim | PASS | `claimed` set before mint; `test_Q3_*` |
| Lots: full backing, carry-over, redeem once, no withdraw/issue race | PASS | I5–I7 invariants |
| Markets: escrow, rounding, slippage and deadline, allowlist, reentrancy | PASS | Market invariants; `MarketReentrancy` |
| No admin, pause or upgrade path; wiring immutable | PASS | Code; `verify_live.py` |
| Deployed bytecode = audited source | PASS | Sourcify exact match ×6 (`56-live-verification.json`) |
| Constructor parameters = deployment record | PASS | `verify_live.py` 60/60 |
| Independent external audit | NOT IMPLEMENTED | Owner decision D-018 |
| Static analysis | PARTIAL | Slither results in `STATIC_ANALYSIS.md` (not re-run) |

## Deployment and operations

| Item | Status | Evidence |
|---|---|---|
| Live site uses the v2 PROOF contracts (not tPROOF, not v1) | PASS | `/api/config`; Railway `PROOFMINT_SYSTEM_FILE`; `verify_live.py` |
| Live API values equal chain values | PASS | Field-by-field comparison (backend review) |
| Live commit identified | PASS | Live files byte-equal to `32de667` |
| Public GitHub docs match the deployment | FAIL (D-2) | `main` says "tPROOF preview"; fixed in `2323cea`, not pushed |
| Indexer survives RPC outages | FAIL (B-3) | Thread dies; health stays 200 |
| Portfolio works for active miners on public RPC | FAIL (B-1) | Batch limit 30–50 calls |
| Order book complete and spam-resistant | FAIL (B-2) | First 500 orders only |
| API scales with history | FAIL (B-4) | Full scans per request |
| API input limits, timeouts, generic errors | FAIL (B-6, B-7, B-8) | Live and local repros |
| Security headers (CSP, frame-ancestors) | FAIL (B-13) | Live headers |
| Assistant cost exposure | PASS today | No `ANTHROPIC_API_KEY` in Railway (B-5 latent) |
| Health endpoint reflecting indexer state | PARTIAL | `/api/health` in `2323cea`, not deployed |
| Railway replicas = 1, volume backups, restart policy, external uptime alert | UNVERIFIED | Owner dashboard items O-1 to O-8 below |

## Miner

| Item | Status | Evidence |
|---|---|---|
| Release checksum matches published file | PASS | Three-way match `d0fce526…8e07` |
| Package free of secrets; no auto-update or telemetry | PASS | 312-entry scan; URL grep |
| Gas key never printed, logged or sent | PASS | Code review; 0 occurrences in logs |
| Gas key file permissions and overwrite safety | FAIL (M-8) | Inherited ACLs; silent overwrite |
| Payout address validation | FAIL (U-1) | Syntax-only check |
| Fails clearly on GPU or driver errors | FAIL (M-2) | Exits 0; window can close |
| Proof submission retries and nonce handling | FAIL (M-3) | One attempt; shared-key collisions |
| Code-signed | NOT IMPLEMENTED | NotSigned; disclosed |
| Reproducible build | NOT IMPLEMENTED | Unpinned dependencies |
| GTX 1660 SUPER, Windows, OpenCL | PASS (earlier runs) | Packaged first-run test; selftest |
| Packaged exe at launch parameters (N = 2^26, lots, finalized) | UNVERIFIED (M-10) | Tested only at N = 2^24, no lots |
| Other GPUs, AMD/Intel, multi-GPU, Linux | UNVERIFIED | No hardware |
| CUDA 24-hour stability | PARTIAL | Run 5 in progress: 365 accepted / 0 rejected at about 3 h |

## Website and documentation

| Item | Status | Evidence |
|---|---|---|
| All routes render, no overflow at 375 and 1366 px | PASS | Headless runs |
| API strings escaped (no XSS) | PASS | `esc()` review; probes |
| Wallet modal (injected, EIP-6963, deep links) | PASS | 36/36 live (fake wallet) |
| Estimator accurate and labelled | FAIL (W-1, W-4, W-13) | 11,760 PROOF/day for any hashrate |
| Hardware claims match testing | FAIL (W-2, D-3) | Site claims NVIDIA/AMD/Intel |
| Lot page for unknown ids | FAIL (W-5) | Renders "BACKED" |
| Fee destination described correctly | FAIL (W-7) | Says treasury; it is an EOA |
| Retired v1 warning on site | NOT IMPLEMENTED (W-8) | README only |
| Risk disclosure complete and visible | PARTIAL (W-9) | Footer-only; missing topics |
| Assistant safe and current | FAIL (W-6) | Recommends the key-in-env lots CLI |
| No "audited" claims | FAIL (D-1) | `ARCHITECTURE.md:58` |
| Explains separate PoW protocol vs BSC consensus | NOT IMPLEMENTED (D-5) | — |
| Marketplace user docs (fees, quotes, escrow) | NOT IMPLEMENTED (D-6) | — |
| No launchpad, token creation or official pool; no WalletConnect | PASS | Code and bundle review |
| Terms of use and privacy notice | NOT IMPLEMENTED | Owner + legal |

## Real-world checks

| Item | Status |
|---|---|
| Connect, switch network: MetaMask, Trust, OKX, Rabby | NOT TESTED (APPROVAL REQUIRED) |
| Claim, withdraw, issue lot, redeem, send lot with a real wallet | NOT TESTED (APPROVAL REQUIRED; possible only after mining opens) |
| PROOF and lot market lifecycle with real wallets (approve, list, buy, cancel, bid, sell into bid) | NOT TESTED (APPROVAL REQUIRED; site gate opens 2026-12-18) |
| Mobile wallet deep links on real phones | NOT TESTED (APPROVAL REQUIRED) |
| GPU pool end to end | NOT IMPLEMENTED (no official pool, D-019) |

## Owner checks in the Railway dashboard (O-1 to O-8)

1. Active deployment is the intended commit. Source is CLI upload or GitHub; auto-deploy is off for other branches.
2. Builder is Dockerfile; start command `python -m indexer.serve`; health check `/api/config`; restart policy (consider ALWAYS).
3. **Replicas = 1** (SQLite on a volume).
4. These are exactly: `PROOFMINT_SYSTEM_FILE=deployments/56-system.json` and `PROOFMINT_DB=/data/proofmint-launch-v2.db`. These are absent: `PROOFMINT_SYSTEM_JSON`, `PROOFMINT_MARKET_OPENS_AT`, `PROOFMINT_NOTICE`.
5. If `ANTHROPIC_API_KEY` is ever added: seal it, set a spend limit, and fix B-5 first.
6. A paid RPC URL with a key: seal it, and fix B-8 first.
7. Volume `/data` attached only to `proofmint-web`; backups enabled if available; old preview DB files noted.
8. Project members, 2FA, unused tokens revoked. External uptime alert on `/api/health` once it is deployed.
