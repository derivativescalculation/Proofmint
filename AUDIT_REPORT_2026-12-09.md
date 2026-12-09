# ProofMint: end-to-end technical, website and launch-readiness audit

> Point-in-time report on the v2 deployment, which was retired before mining opened. Current contracts and dates: README.md.

Date: 2026-12-09 (UTC). Audited commit: `2323ceab60d3fd36999087d9d8edb5ea35e46fe3` on branch `audit/2026-12-09`. The live site runs `32de667`. The commits are compared in §B.

This is an internal audit, carried out by the project's own engineering tooling and reviewers. **It is not an independent security audit** and must not be presented as one.

Method:
- Four parallel read-only reviews:
  - contracts and accounting;
  - miner and Autolykos;
  - backend, API and operations;
  - website and docs.
- A lead pass that ran every test suite.
- Re-verification of the critical findings by hand.

No contracts were deployed. No mainnet transactions were sent. No Railway setting was changed. Nothing was pushed.

Evidence labels:
- **[verified]**: directly checked (code read, test run, chain call or live request).
- **[inferred]**: follows from the code but was not executed.
- **[documented]**: stated in project documents only.
- **[not verified]**.

---

## A. Executive summary

**Overall status: NOT READY.** The deployed mining contract has a consensus-level flaw that cannot be fixed without a redeploy. Several off-chain defects would also hurt users in the first days after mining opens (2026-12-11 02:39:20 UTC).

**Live site uses real PROOF, not tPROOF [verified].** Evidence:
- The live `/api/config` names exactly the six v2 contracts in `deployments/56-system.json`, and none of the retired v1 or tPROOF contracts.
- Railway has `PROOFMINT_SYSTEM_FILE=deployments/56-system.json`, read through the Railway CLI by the lead auditor; names and non-secret values only.
- `tools/verify_live.py` passed 60/60 on-chain checks (`deployments/56-live-verification.json`). These cover the creation transactions, all contract-to-contract wiring, every immutable parameter, Sourcify exact runtime matches for all six contracts, and the live site config.

**Five most important findings:**
1. **C-1, Critical [verified, PoC].** `ProofMining.submit` credits a difficulty the miner chooses *after* hashing. Difficulty is not bound into the job header. A miner can claim the largest difficulty a hit allows.
   - Same hashing, honest miner: 67.3 PROOF. Post-hoc miner: 432.7 PROOF.
   - It also games the participation tiers (D-020), which set emission.
   - Requires a redeploy.
2. **C-2, High [verified, PoC].** The same root cause lets anyone copy a pending proof and submit it first at the minimum difficulty. The victim is credited 16 instead of 4,096 in the PoC; at launch settings the victim loses about 99.7% of each proof. Requires a redeploy.
3. **U-1, High [verified].** The payout address is "your own wallet; it needs no BNB", which is wrong in two ways:
   - With lots enabled, rewards are credited in `MiningLots`, and only the payout address itself (`msg.sender`) can withdraw them. So it needs BNB.
   - An exchange deposit address or a contract loses the rewards permanently. The miner accepts any syntactically valid address, including the zero address.
4. **B-1/B-3/B-4, High [verified]** (backend availability):
   - The Portfolio API breaks for an active miner after about a day, because the public RPC rejects batches over about 30 calls.
   - The indexer thread dies permanently on an RPC outage while the health check stays green.
   - Every request scans the whole event table.
5. **W-1, High [verified].** Before launch, the estimator tells every visitor they will mine **11,760 PROOF/day** whatever their hashrate (45 MH/s and 5,000 MH/s give the same answer), and shows "Profit / day $116" at a $0.01 price.

**Largest blockers to a safe public launch:** C-1 and C-2, which need a fixed contract, a redeploy, a new miner build and a new genesis. Then U-1, B-1 to B-4, W-1, W-2 and D-1/D-2. Real-wallet testing has not been done (it needs owner approval).

---

## B. Verified system map

| Component | What runs | Source of truth | Version |
|---|---|---|---|
| Contracts (BSC, chain 56) | ProofMining `0xB641f0Dc5bb0672843F9e4a24fcf5827944D16CC`, ProofToken `0x4E189932E1415b6C6280a1071a11DB06604c8842`, MiningLots `0xcC6A7156569f8B2dbf6F5f6e68E5c7C587704579`, Treasury `0x514318876d0aBe7f64C25Fc8F5d2aC682bcF1b25`, ProofMarket `0x7a74FEDd0E0eAb40C90Ce7430171021A425b7c39`, LotMarket `0x89B5d5B3186Bb3F1753E2d13c6fB3Ab0E82681d5` | Chain, verified with Sourcify exact match; `deployments/56-system.json`; `deployments/56-live-verification.json` | Deploy block 138260148. Immutable, no admin |
| Retired v1 (still live, immutable) | ProofMining `0x482601DC3B0f69837CEDDaE374ea68A6Bb56Dd24`, token `0x77aC458C5a0Ec8F7186f606c8bae7BE508aad7C9` | `deployments/56-system-retired-v1.json` | Opens 2026-12-10 16:46 UTC, before v2 |
| Website + API + indexer | One container: `python -m indexer.serve` (stdlib HTTP server, SQLite on volume `/data`) | Railway `proofmint` / `proofmint-web`, deployment `23f9824f` (CLI `railway up`, not GitHub) | `32de667`. Live `/app.js`, `/` and `/wallet.js` are byte-identical to `git show 32de667:web/...` [verified] |
| RPC | Reads `https://bsc-dataseed.bnbchain.org`; logs `https://bsc-rpc.publicnode.com` | Railway variables [verified, names and values] | — |
| Miner (Windows) | `ProofMint-Miner-1.0.0-windows-x64.zip`, OpenCL only, first-run wizard, local gas wallet, auto-claim | GitHub release `v1.0.0` → tag at `32de667` | SHA-256 `d0fce526…8e07`. The published file, the GitHub digest and the local build are identical [verified] |
| Miner (source) | `python -m proofminer` / `proofminer.app` | Repository | Unchanged `32de667` → `2323cea` |
| Local only (not deployed, not pushed) | `2323cea`: miner dashboard, `/api/health`, indexer DB-contract guard, `tools/verify_live.py`, README/DEPLOY_RAILWAY/GO_LIVE fixes. Branch `design/miner-dashboard` (`ce935c1` + uncommitted): dashboard v2, Mine page redesign, media byte-range support, miner title-line fix | — | — |

**Source-of-truth table**

| Setting | Actual value | Where from | Independently verified |
|---|---|---|---|
| Chain ID | 56 | `eth_chainId`, `/api/config` | Yes |
| Genesis (mining opens) | 1796956760 = 2026-12-11 02:39:20 UTC | `ProofMining.genesis()` | Yes |
| Epoch / grace | 3600 s / 600 s | Contract immutables | Yes |
| Reward per epoch | 500 PROOF; 2,000 from 4.5 GH/s; 20,000 from 45 GH/s (previous epoch's credited work ÷ 3600); no halving | `tiers()`, `initialEpochReward`, `halvingInterval = 2^64−1` | Yes. **See C-1: "credited work" is not real hashrate** |
| Supply cap | 21,000,000 PROOF | `maxSupply`, `ProofToken.cap()` | Yes |
| Mining fee | 2%, minted to `0x23092ad06aFA77eb3e49fBfF9eFc15e364FF7bb6` (an EOA, not the Treasury contract) | `feeBps`, `feeRecipient`, `eth_getCode` = `0x` | Yes |
| Lot size | 10 PROOF | `MiningLots.lotSize()` | Yes |
| Taker fee | 0.5% on both markets, to the Treasury contract | Immutables | Yes |
| Quote tokens | USDT `0x55d3…7955`, USDC `0x8AC7…580d`, WBNB `0xbb4C…095c` (all 18 decimals) | `quoteTokens()` | Yes |
| Treasury timelock | 48 h, owner `0x2309…7bb6` | `delay()`, `owner()` | Yes |
| Website market gate | 2026-12-18 02:39:20 UTC (website only; the contracts are usable now) | `/api/config.marketOpensAt` | Yes |
| PoW table | N = 2^26 elements (2 GiB on the GPU at 32 B/element) | `tableSize()` | Yes |
| Older documented values (300 PROOF/epoch, halving 35,000) | Superseded by D-020. The only remaining statement of them is the comment at `tools/deploy.py:55-57` | — | Yes |

---

## C. Deployment and configuration findings

- **tPROOF vs PROOF resolved: the live site serves the real v2 PROOF contracts [verified].** The contradiction was in the documentation only:
  - `README.md` and `docs/DEPLOY_RAILWAY.md` on GitHub `main` still say "tPROOF preview".
  - This is fixed in local `2323cea`, which has not been pushed.
  - **Until it is pushed, the public GitHub docs are wrong (D-2).**
- **Railway [verified via CLI]:**
  - Variables present (names): `PROOFMINT_DB`, `PROOFMINT_LOGS_RPC`, `PROOFMINT_RPC`, `PROOFMINT_STEP`, `PROOFMINT_SYSTEM_FILE`, plus Railway's own variables.
  - **No `ANTHROPIC_API_KEY`**, so the assistant runs on its built-in rules.
  - No `PROOFMINT_SYSTEM_JSON`, `PROOFMINT_MARKET_OPENS_AT` or `PROOFMINT_NOTICE` overrides.
  - The deployment comes from a CLI upload, not GitHub auto-deploy.
- **Frontend and backend cannot drift:** one image and one process serve both.
- **The DB contract guard is only in `2323cea`.** A database without `contracts` metadata (the live one) is adopted without checking. The live DB shows no foreign data: every list is empty before launch.
- **Owner must verify in the Railway dashboard** (see §L, items O-1 to O-8): replicas = 1, volume backups, restart policy, and an external uptime monitor on `/api/health` once `2323cea` is deployed.

---

## D. Page-by-page website review

The page table, data sources and responsive checks are in Appendix 1 (website review). Every route was rendered at 375 px and 1366 px with no horizontal overflow [verified]. Every string coming from the API is escaped with `esc()` [verified].

Issues by route:

| Route | Status | Main issues |
|---|---|---|
| `#/` Overview | Works (pre-launch) | Fee said to go "to the treasury" (W-7); no warning about the retired v1 token (W-8); trust badges omit "not audited" (W-9) |
| `#/explorer…`, `#/epoch/N` | Works | Search input has no label; future epochs render as empty instead of "not opened" |
| `#/miner/<addr>` | Works | Raw revert text for invalid addresses (W-18) |
| `#/lot/N` | **Broken for unknown lots** | Non-existent lots render as "BACKED · Mined by 0x000…0 · Issued 1970" (W-5) [verified live: `/api/lots/1`] |
| `#/trade`, `#/trade/lots` | Countdown (website gate) | Gate wording implies a protocol rule (W-10); lot buyer fee not shown (W-16); book built from only the first 500 orders (B-2) |
| `#/portfolio` | Disconnected state works; connected flows NOT TESTED (approval required) | Fails for active miners after about 1 day (B-1) |
| `#/mine` | **Issues** | Estimator 11,760 PROOF/day for everyone (W-1); untested hardware claims (W-2); "payout wallet needs no BNB" (U-1); no "before electricity / not guaranteed" labels (W-4); unsafe assistant advice (W-6) |
| `#/risks` | Works; incomplete | Footer-only link; missing liquidity, retired token, unsigned binary, hot fee wallet (W-9) |
| Wallet modal | Works (36/36 checks with a fake wallet, live) | No focus trap; `switchChain` error not surfaced (W-17) |

---

## E. Mine section and miner review

**Download and release integrity [verified]:**
- The `v1.0.0` tag is at `32de667`.
- The published `SHA256SUMS.txt`, the GitHub asset digest and an independent download all equal `d0fce52640b05b73ddc140f7650ad996cf3e6528a4b2ca105f624a79c6678e07`.
- The zip has 312 entries: no `.env`, keys, config or logs.
- The packaged Python modules are structurally identical to source.
- Kernels, ABIs and `launch.json` are byte-identical.
- The only network endpoint is the RPC. There is no auto-update and no telemetry upload.
- **Not code-signed** (`Get-AuthenticodeSignature` = NotSigned). The release notes and README disclose this.
- The build is traceable to a commit but **not reproducible** (unpinned `pip install`).
- The PowerShell one-liner in the redesigned Mine page was run end to end by the lead auditor: download, checksum match, extract; the exe was not launched.

**GPU compatibility:**
- Tested: NVIDIA GTX 1660 SUPER, Windows 11, OpenCL [verified in earlier runs; re-run blocked during this audit because the GPU was busy with the stability run].
- Not tested: other GPUs, AMD/Intel, multi-GPU, Linux.
- The site says "Works with NVIDIA, AMD and Intel GPUs" (W-2). The memory pre-check and temperature protection use NVML, so they work on NVIDIA only (M-4).
- Invalid proofs cannot be submitted from an untested GPU: there is a per-epoch self-test plus a CPU re-check of every nonce [verified in code]. Failures are not clear, though: the process can stop and the window close (M-2).

**Wallet safety [verified]:**
- The gas key is generated locally, stored in plaintext in `proofminer-gas-wallet.env`, used only to sign, and never printed, logged or sent. A grep of logs and config counted 0 occurrences.
- Defects:
  - The file inherits permissive ACLs: Authenticated Users can modify it.
  - An unparseable existing file is overwritten silently.
  - In the from-source flow the file lands in the cloned repo and is not git-ignored (M-8).
  - Copying a configured folder to a second PC shares one gas key and causes nonce collisions (M-3).
- The payout address is not validated beyond syntax (U-1).

**Profitability estimator [verified]:**
- The formula `R·24·h/(H+h)·0.98` matches the contract's expected value.
- The frontend sends `power_w=0&kwh_usd=0`, and no result is labelled as excluding electricity (W-4).
- Before launch, or with no indexed hashrate, `H = 0`, so share = 100% (W-1).
- The tier the user's own hashrate would trigger is ignored.
- Non-finite and negative inputs produce `NaN`/`Infinity` or negative gas (W-13).

**Algorithm correctness:**
- [verified] The Python reference matches Ergo's `hitForVersion2`; the official Ergo vector passes.
- [verified] Solidity passes the Ergo vector, 10 shared vectors and a 65-run FFI differential fuzz against Python.
- [verified] The independent JS verifier matches 10/10.
- [verified in code] The OpenCL and CUDA kernels agree in BLAKE2b schedule, byte order, element layout, windowing and carries.
- [documented] GPU vector runs are recorded in `docs/STEP3_CUDA.md`.
- The job header binds chain, contract, epoch, challenge, beneficiary and tip, **but not difficulty (C-1)**.

**Performance and stability:**
- [documented] OpenCL 47.1–47.2 MH/s and CUDA 39.4 MH/s on the 1660 SUPER.
- [verified] CUDA stability run 5: started 2026-12-09 02:47 UTC; at about 3 h it had 365 accepted, 0 rejected, 1 stale. It finishes about 2026-12-10 02:47 UTC.
- The packaged exe was tested only with a 0.5 GiB table, 120 s epochs, no lots and a shared GPU (M-10). Its standalone hashrate at launch parameters has not been measured.

---

## F. Smart-contract review

### C-1: Critical. Difficulty chosen after hashing
- **Where:**
  - `contracts/src/ProofMining.sol:180-202` (`submit`);
  - `:312-318` (`_jobHeader`: `keccak256(abi.encode(JOB_TAG, chainid, this, epoch, challenge, beneficiary, tipBps))`).
- **Problem:**
  - `difficulty` is a free argument, checked only by `h < (2^256−1)/difficulty` and credited in full as work.
  - The spent key `keccak(header‖nonce)` also ignores it.
  - So a miner hashes first and then declares `d = min(⌊(2^256−1)/(h+1)⌋, 2^128)`.
  - "Expected credit per hash = 1" (`spec/PROTOCOL.md:69-72`, `docs/SECURITY_REVIEW.md` Q1) holds only if `d` is fixed before hashing.
- **Size of the advantage:**
  - The post-hoc miner's expected credit per hash is `1 + ln(2^128/dmin)`, about 70× at the deployed floor 2^28.
  - It is heavy-tailed; a typical multiple over `n` solutions is about `ln n + 1.6`.
- **Evidence [verified by the lead auditor]:**
  - `scratchpad/poc/test/PostHoc.t.sol::test_postHocDifficultyStealsShare` passes.
  - Both miners hashed the same 1,024 nonces at base difficulty 16.
  - Honest miner: work 1,088, 67.3 PROOF. Post-hoc miner: work 6,991, 432.7 PROOF.
- **Tiers (D-020):**
  - A single lucky proof can lift the previous epoch's "credited work" past the 4.5 GH/s or 45 GH/s thresholds.
  - Analytic estimate: with 50 GPUs, P(tier ≥ 1) is about 41% per epoch and the expected reward about 4× the honest 500.
  - Emission is no longer tied to real hashrate. At 20,000 per epoch the cap runs out in about 43 days.
  - The explorer and dashboard hashrate are inflated in the same way.
- **Impact:**
  - Honest miners are systematically diluted, and rational miners will all switch.
  - Rewards become a lottery.
  - The emission schedule can be manipulated.
- **Fix:**
  - Bind `difficulty` into the job header (and with it into the spent key), e.g. `keccak256(abi.encode(JOB_TAG, chainid, this, epoch, challenge, beneficiary, tipBps, difficulty))`.
  - The miner already fixes `d` before searching (`miner/proofminer/__main__.py:357`), so only the host-side header changes. The GPU kernels and Autolykos are unchanged.
  - Optionally bind the relayer address for tips (see Info-10).
- **Tests:**
  - A post-hoc `d` must fail.
  - A front-run at a lower `d` must fail.
  - A statistical test that credited work divided by hashes stays near 1.
  - A tier test where one lucky proof cannot cross a threshold.
- **Redeploy: required** (ProofMining, and with it ProofToken, MiningLots and LotMarket, since their addresses are wired together). The retired v1 has the same flaw.

### C-2: High. Front-run downgrade of pending proofs
- **Where:** `ProofMining.sol:191-194`.
- **Scenario:**
  - A watcher copies `submit(e, B, tip, nonce, D)` from the public mempool and resubmits it with `minDifficulty` and higher gas.
  - The key is spent; the victim's transaction reverts with `DuplicateSolution`, and the victim is credited `dmin`.
  - PoC `test_frontRunDowngradesVictimCredit` passes [verified]: 4,096 → 16.
  - At launch the default miner proof has `d ≈ 8.5e10` against `dmin = 2.7e8`, so about 99.7% of each proof is lost.
- **Fix:** same as C-1.
- **Interim (no redeploy):** submit through a private or MEV-protected RPC.
- **Redeploy:** required for a real fix.

### Medium, Low and Informational (contracts)

- **U-1 (High, user funds; see §J).** `MiningLots.withdraw`/`issueLots` act only for `msg.sender` (`MiningLots.sol:82-106`). Rewards for an address the user cannot sign with are stranded permanently.
- **M-3c, Medium.** The retired v1 contract mints a second "ProofMint/PROOF" token, with live v1 markets, about 10 h before v2 opens. Off-chain mitigation only.
- **L-1, Low.** The fee recipient and the Treasury owner are the same immutable hot EOA. The 2% fee is not timelocked, and the owner cannot be rotated (accepted in D-018; must be disclosed).
- **L-2, Low.** A third party can front-run one `claim`, which reverts a whole `claimMany` batch (griefing only).
- **L-3, Low.** `reference/audit.py:211` checks backing with `==`, so a 1-wei donation raises a false "not fully backed" alarm.
- **L-4, Low.** The invariant suites run without fee, tiers or the launch cap together, and nothing tests post-hoc difficulty or front-run ordering.
- **Informational:**
  - `spec/PROTOCOL.md:93` `EpochOpened` field list is stale.
  - The tier measurement excludes grace-window work.
  - Zero-work epochs consume cap but are never minted, so final supply can be below 21M.
  - `Autolykos2.compress` checks only `success` (safe because 0x09 exists on BSC).
  - The LotMarket "owner or operator" comments are wrong (owner only, which is safe).
  - Tokens sent directly to the contracts are unrecoverable.
  - `activeOrders` overflows on a huge `limit` (view only).
  - "backingHeld" includes unissued entitlement.
  - USDT and USDC on BSC are upgradeable proxies.
  - The tip goes to whoever lands the transaction first.
  - Difficulty-floor pumping is bounded.
  - PoolPayout's operator is trusted (not deployed).

**Verified sound** (with tests): see §G and Appendix 2:
- access control and immutability (no owner, pause or upgrade path);
- only ProofMining can mint;
- no double claim; disjoint submit and claim windows;
- replay, duplicate, skipped-epoch and future-epoch rejection;
- fixed-width ABI inputs;
- bounded retarget;
- `nonReentrant` on every market entry point, with checks-effects-interactions;
- escrow rounding;
- slippage and deadline parameters;
- quote allowlist;
- correct Treasury timelock.

---

## G. Tokenomics and accounting review

These invariants hold in the code; the exact enforcing lines and tests are in Appendix 2 [verified by test run: 116 passed]:

| # | Invariant | Tests |
|---|---|---|
| I1 | `emissionAssigned = Σ reward(opened epochs) ≤ maxSupply = token.cap()` | `test_supplyNeverExceedsCap`, `testFuzz_capHolds`, `test_emissionStopsAtTheCap` |
| I2 | Per epoch: `Σ (fee + amount) = Σ ⌊R·w/W⌋ ≤ R` (the fee comes out of the miner's share) | `testFuzz_feeSplitConserves`, `testFuzz_Q7_*`, `invariant_epochClaimsWithinEpochReward` |
| I3 | `totalSupply = Σ Claimed + Σ MiningFee ≤ emissionAssigned` | `invariant_supplyEqualsClaims` (fee 0), `reference/audit.py` |
| I4 | `totalWork[e] = Σ workOf[e][a]` | `invariant_totalWorkEqualsSumOfAccounts` |
| I5 | `balanceOf(MiningLots) = outstanding·lotSize + Σ progress` | `invariant_fullyBacked` |
| I6 | `credited = consumed + progress`; issuance and withdrawal debit the same `progress` atomically (no race, no double spend) | `invariant_entitlementConserved` |
| I7 | `outstanding = totalIssued − totalRedeemed`; redeem burns before paying (redeem once) | `invariant_lotCounters`, `test_redeemOnceBurnsAndPaysOwner` |
| I8 | Market escrow equals open orders and bids; buy escrow rounds up, fills round down | `invariant_escrowEqualsOpenOrders`, `invariant_buyEscrowCoversRemaining`, LotMarket invariants |
| I9 | Treasury reserves + pending proposals = assigned ≤ balance | `invariant_reserveAccounting` |

**What these invariants do not cover:**
- The intended economic invariant, "credited work ≈ real hashes", **does not hold** (C-1, C-2).
- Fractional entitlement carries forward [verified, `test_remainderCarriesForwardAcrossEpochs`].
- Direct withdrawal is optional [verified].
- Reorgs: claims are on-chain and idempotent (`claimed` is set before the mint). The indexer's reorg handling is covered in B-10.

**Code, UI, API and docs mismatches:**
- The estimator shows 100% share before launch (W-1).
- "Fee to the treasury" when it actually goes to the EOA (W-7).
- "Hashrate cannot inflate rewards" in `docs/ARCHITECTURE.md:116-117,168` (false under D-020, and also because of C-1).
- `tools/deploy.py:55-57` still says 300 per epoch and halving.
- "Mining ends when 21,000,000 have been issued" (MINING.md:52): the minted supply can end below 21M.

---

## H. Marketplace review

| Area | Finding |
|---|---|
| **ProofMarket** [verified in code and tests] | Place, partially fill and cancel orders; escrow and refunds; fee rounding; quote allowlist; `maxQuoteIn`/`minQuoteOut` + deadline; stale orders are skipped; `nonReentrant`. The contracts are open now; only the website waits until 2026-12-18. |
| **LotMarket** [verified in code and tests] | List, buy, cancel, bid for any lot, sell into bids. Redeemed (burned) lots cannot be listed or sold. Escrowed lots cannot be redeemed. Only owners can list. |
| **B-2, High** (API and UI) | `indexer/api.py` `market_view` reads only `activeOrders(0, 500)`. Spam orders at 1-wei prices, costing gas only, can hide every real order, and the UI's "sell to best bid" then routes into the attacker's chosen bid. Expired orders and bids are not filtered. **Fix:** page through all orders, or build the book from indexed events; filter expired and dust orders. |
| **W-16, Low** | The lot buyer's 0.5% fee is not shown before buying. |
| **Liquidity** | The UI does not promise liquidity. The Risks page should say plainly that there may be no buyers (W-9). |
| **Full lifecycle with real wallets** | **NOT TESTED: approval required** (it needs real mainnet transactions). Local lifecycle coverage: the browser end-to-end test, which passed at `2323cea`, plus the mainnet-fork rehearsal (`tools/launch_rehearsal.py`, 29 checks). |

---

## I. Backend, API, indexer and infrastructure review

| ID | Severity | Finding | Evidence |
|---|---|---|---|
| B-1 | High | `/api/claimable/<a>` and `/api/miners/<a>` send one batch of 2 calls per historical epoch. bsc-dataseed rejects batches over 100 and rate-limits `eth_call` batches somewhere between 30 and 50. Portfolio, which holds the web Claim button, breaks for active miners after about 1 day. | Batch probes on the live RPC [verified by reviewer] |
| B-2 | High | Order book capped at 500 orders; spam can hide real orders (§H). | Code |
| B-3 | High | `Indexer.run` calls `safe_head()` outside its `try`. An RPC outage kills the thread; `/api/config` stays 200, so Railway never restarts. | Local repro: thread dead after outage [verified by reviewer] |
| B-4 | High (scale) | Full scans and decoding of every event per request; `proofs(limit=8)` peaks at 215 MB with 150k rows. CPU-bound on one interpreter lock. | Local benchmark [verified by reviewer] |
| B-5 | Low now, High if a key is ever set | `POST /api/assist` is unauthenticated, has no rate limit and allows any origin, and would call `claude-opus-5-5` with `max_tokens=16000`. | No key is set in Railway [verified] |
| B-6 | Medium | Cache keyed on raw `limit`, which is unbounded and never evicted, so memory grows without limit. | Code |
| B-7 | Medium | `Content-Length: -1` bypasses the 20 KB body cap; no socket timeouts. | Local repro (edge behaviour on Railway not tested) |
| B-8 | Medium | Raw exception text is returned to clients. A future keyed RPC URL would leak this way. | Live: `/api/lots/-1`, `/api/miners/0xZZZ` |
| B-9 | Medium-Low | No backoff on non-transient errors. The logs RPC errors with `-32602` when its head lags the dataseed finalized block. | Live probe |
| B-10 | Low | Falls back to head with 0 confirmations when `finalized` fails, so a 1-block reorg can be double-counted. | Code |
| B-11 | Low | SQLite without WAL or busy timeout. | Code |
| B-12 | Low | Lot listings and bids are not expiry-filtered; same-block relist dropped; sort mixes quote tokens. | Code |
| B-13 | Low | No CSP, X-Frame-Options or Referrer-Policy. | Live headers |
| B-14 | Low | `/api/profitability` accepts NaN/Infinity and emits invalid JSON. | Live |
| B-15 | Low | `/api/lots/<unknown>` returns 200 with a zeroed record (see W-5). | Live [verified by lead] |
| W-11 | Medium | At API start, any RPC error in `feeBps()`/`tiers()` silently falls back to "no fee, no tiers", so the site would publish wrong tokenomics. | Code |

**Verified sound:**
- No keys, signing or write paths: the backend cannot award or mint.
- Path traversal blocked (4 live probes).
- SQL parameterised.
- Event coverage complete.
- The cursor and events are committed in one transaction; inserts are idempotent.
- Live API values equal direct chain calls, field by field.

---

## J. Documentation and user-safety review

| ID | Severity | Finding |
|---|---|---|
| U-1 | **High** | The payout address is not validated beyond syntax (`miner/proofminer/app.py:38-47`). The site, MINING.md and the app all say the payout wallet "needs no BNB" and "rewards go there". In fact rewards sit in MiningLots until the payout address itself signs `withdraw`/`issueLots`. An exchange deposit address (the prompt even suggests "OKX"), a contract or a mistyped lowercase address loses rewards permanently; the zero address burns gas on every submit. **Fix:** validate (reject zero, protocol contracts and addresses with code); ask twice; state plainly "a wallet you can sign with, not an exchange address; withdrawing needs a little BNB". |
| D-1 | High | `docs/ARCHITECTURE.md:58` says "the contract code (audited, immutable)". It is not audited. |
| D-2 | High | GitHub `main` (`32de667`) README and DEPLOY_RAILWAY still describe a "tPROOF preview", and list MiningLots and both markets as "not deployed". Fixed in local `2323cea`, not pushed. |
| W-2 / D-3 | High | Hardware and OS claims ("NVIDIA, AMD and Intel", "OpenCL on any vendor", Linux steps with no "untested" note) go beyond what was tested. |
| W-1 | High | The estimator's 11,760 PROOF/day for any hashrate (see §E). |
| W-4 | Medium | No "before electricity" or "not guaranteed" labelling on estimator results; the assistant still mentions power inputs that no longer exist. |
| W-6 / M-9 | Medium | The assistant recommends the `proofminer lots` CLI, which needs the payout wallet's private key in an environment variable. It also has no seed-phrase warning and stale facts (4 proofs per epoch, fixed emission). |
| W-7 | Medium | "2% to the treasury": it goes to an EOA, not the timelocked Treasury contract. |
| W-8 / M-3c | Medium | No on-site warning that the retired v1 "PROOF" opens first. |
| W-9 / D-12 | Medium | Risk disclosure is incomplete and footer-only; there is no explicit "rewards, price, profitability and liquidity are not guaranteed" in README or MINING.md. |
| D-5 | Medium | Nothing explains that this is a separate PoW protocol settled on BSC, not BNB consensus mining. |
| D-6 | Medium | The marketplaces (0.5% taker fee, quote tokens, escrow, expiry, website-only gate) are undocumented for users. GO_LIVE C5 overclaims. |
| M-8 / W-12 | Low-Medium | Gas-key file: permissive ACLs; silent overwrite; not git-ignored in the from-source flow. The site's Linux snippet lacks a venv and `python3`. |
| D-7 to D-13 | Low | GO_LIVE contradictions (Phase D "required" yet F1 done; "WalletConnect"; "reproducible build"); stale proposal and readiness documents without "superseded" banners; `tools/deploy.py` comment; STATUS overstates assistant key-stripping; table size 1.9 vs 2 GiB; test-count drift. |

**Verified OK:**
- No launchpad, token-creation or official-pool features.
- No WalletConnect, relay or project id.
- The Risks page says "no external security audit".
- The release notes are accurate.

---

## K. Test results

The environment for all runs: Windows 11, forge/anvil 1.5.1-stable, Python 3.12.5, web3 7.10.0, Node 20.15.1. Commit `2323cea` unless noted.

| Command | Result |
|---|---|
| `cd contracts && forge test` | **116 passed, 0 failed, 1 skipped** (18 suites) |
| `python -m pytest tests reference -q --ignore=tests/test_web_e2e.py` | **55 passed** |
| `python -m pytest tests/test_web_e2e.py` (headless Chrome, local anvil, every action checked on-chain) | **1 passed** (161 s) |
| `node wallet/test/modal.test.mjs https://proofmint-web-production.up.railway.app/` (fake in-page wallet, no signing) | **36/36 passed** (live `32de667`) |
| `python tools/verify_live.py` | **60/60** → `deployments/56-live-verification.json` |
| `python tools/launch_watch.py --audit` | **OK**: 35 checks; not started; mining opens in about 45 h |
| PoC `forge test -vv` (scratchpad `poc/`, repo sources via remappings) | **2 passed**: proves C-1 and C-2 |
| Reviewer runs | `forge test --match-path test/Autolykos2*`: 3 passed, 1 skipped. FFI differential fuzz: 65 runs passed. `node tools/js-verifier/verify-vectors.mjs`: 10/10. `pytest tests/test_indexer_api.py`: 15 passed. Targeted invariant and market suites: 54 passed. |
| Release check | Published SHA256SUMS = GitHub digest = independent download = `d0fce526…8e07`. 312 zip entries, no secrets. |
| Secrets scan of all git history | No `.env` or key files ever committed. The only 64-hex values in tracked files are anvil's public dev key and BSC genesis block hashes. |
| CUDA stability run 5 (in progress) | About 3 h: 365 accepted, 0 rejected, 1 stale |

**Not run:**
- GPU selftest, benchmark or vectors: the GPU was busy with the stability run.
- Slither: not re-run; previous results are in `docs/STATIC_ANALYSIS.md`.
- Linux, AMD/Intel, multi-GPU: no hardware.
- Real-wallet transactions: approval required.
- Packaged exe at launch parameters (N = 2^26, lots, finalized tag).

---

## L. Launch-readiness checklist

See `LAUNCH_READINESS_CHECKLIST.md` (every item with status and evidence).

---

## M. Prioritized remediation plan

### Launch blockers

| ID | Sev | Component | Fix | Tests | Redeploy | Owner approval |
|---|---|---|---|---|---|---|
| C-1, C-2 | Critical/High | ProofMining | Bind `difficulty` (and optionally the relayer) into `_jobHeader`; miner host computes the header per `d`; fork rehearsal; Sourcify; new release; new genesis | Post-hoc and front-run rejection; work-per-hash statistic; tier robustness | **Yes**: ProofMining (+ Token, Lots, LotMarket). v2 becomes "retired v2" and still opens on 2026-12-11 | **Yes**: decision on redeploy and new genesis; spends deploy gas |
| U-1 | High | Miner, site, docs | Validate the payout address; copy: "must be a wallet you can sign with; withdrawing needs a little BNB" | Validation unit tests | No | Copy only |
| B-1 | High | API | Subtract claimed epochs; batches of 20 or fewer with backoff; per-address cache; Portfolio `allSettled` | Mock RPC with a batch limit | No | No |
| B-2 | High | API | Full order pagination or event-built book; filter expired and dust | 600-order test | No | No |
| B-3 | High | Indexer | Full `try` with backoff; watchdog that exits the process | RPC-down test | No | No |
| B-4 | High | API | Indexed tables and SQL limits; per-address caching | 200k-row benchmark | No | No |
| W-1, W-4, W-13 | High/Med | Estimator | No per-day figure without network data; model the user's tier; "before electricity, not guaranteed"; validate inputs | Estimator tests | No | No |
| W-2, D-3 | High | Site, docs | Tested-hardware wording (Appendix 3) | — | No | No |
| D-1, D-2 | High | Docs | Remove "audited"; push the corrected README/docs | — | No | Push approval |
| — | — | Wallets | Real-wallet pass (MetaMask, Trust, OKX, Rabby): connect, switch, claim, withdraw, issue, redeem, send; markets later | Manual checklist | No | **Yes**: real transactions |

### Before or shortly after launch
- W-5 (404 for unknown lots);
- W-6/M-9 (assistant safety);
- W-7 (fee wording);
- W-8 (retired-token warning);
- W-9 (risks);
- W-11 (fail-closed config);
- B-6, B-7, B-8 (input limits, timeouts, generic errors);
- M-2 (worker restart, pause on exit);
- M-3 (submit retry, local nonce, balance watch, one gas wallet per PC);
- M-5 (device selection);
- M-8 (key file ACL, no overwrite, gitignore);
- D-5, D-6 (protocol and markets docs).

### Can wait
- B-9 to B-15;
- M-6, M-7, M-10, M-11;
- W-10, W-12, W-14 to W-22;
- L-1 to L-5;
- D-7 to D-13;
- external audit, code signing and Linux/multi-GPU validation: required before *meaningful* launch, but not code defects.

---

## Appendices

1. **Website review:** page table, W-1 to W-22 and D-1 to D-13 with reproduction steps, as delivered by the website reviewer and summarised above. Screenshots in the session scratchpad.
2. **Contract review:** C-1, C-2, M/L/Info items, invariant table with code lines.
3. **Recommended hardware wording:**
   > Tested: NVIDIA GeForce GTX 1660 SUPER (6 GB), Windows 11, OpenCL. Expected to work, untested: other NVIDIA, AMD and Intel GPUs with OpenCL 1.2 and at least 4 GB of VRAM; the miner runs a GPU self-test each epoch and stops if results don't match. Memory pre-check and temperature protection work on NVIDIA only. Linux: instructions provided, not yet tested on hardware. Multiple GPUs: untested. The Windows build is not code-signed.
4. **Raw reviewer reports** are kept in the session record. Key reproductions:
   - `scratchpad/poc/` (C-1, C-2);
   - `scratchpad/repro.py` (B-3, B-4, B-7);
   - `scratchpad/mem.py` (B-4);
   - `scratchpad/chain.py` (B-1 batch probes).
