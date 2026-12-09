# ProofMint — BNB Smart Chain Mainnet Readiness Assessment

> **Historical document.** Superseded by the deployed system. Current state: README.md, docs/STATUS.md,
> docs/DECISIONS.md (D-017 to D-022). Statements below about deployment status, lot size or launch
> readiness describe the time of writing.

Date: 2026-12-08. Code: Step 1 consensus code (`580ac91`) plus one non-consensus change: token name and
symbol are now constructor parameters (branch `step2-mainnet-test`). **Nothing has been deployed, minted,
transferred or signed on mainnet.** All mainnet numbers below come from read-only calls against live BSC
nodes (`tools/mainnet_readonly_checks.py`, output in `deployments/56-readonly.json`).

## Verdict

| Decision | Recommendation |
|---|---|
| **Plan A** — mainnet infrastructure testing without deployment | **GO** (executed; all checks passed) |
| **Plan B** — mainnet deployment of the labelled *test* token (tPROOF, cap 2 tPROOF, worthless) with a 0.01 BNB spend cap | **EXECUTED and PASSED** (owner's go). Record: [MAINNET_TEST.md](MAINNET_TEST.md); spend 0.00206 BNB |
| **Real $PROOF launch** on mainnet | **NO-GO**: tokenomics are not final, the contracts are not externally audited, and the contracts are immutable |

## 1. Tests that can run against mainnet without deploying

These are all read-only. They use `eth_call` / `eth_estimateGas` with **state overrides**: compiled code is
placed in the node's simulation layer only, so the real BSC client executes it and nothing is broadcast.

| Test | Result on BSC mainnet |
|---|---|
| Chain identity: chain id 56 + genesis `0x0d21840a…3b02d2d57b5b` on two independent operators (bnbchain.org, defibit.io) | ✅ |
| BLAKE2b precompile `0x09` vs `hashlib` | ✅ |
| Our Autolykos v2 verifier executed **by the BSC client** on all 10 shared vectors (incl. Ergo's official vector) | ✅ 10/10 |
| `ProofMining.jobHeader` on the BSC client == independent Python computation for chain 56 | ✅ |
| `submit()` with a CPU-found difficulty-16 proof accepted by the BSC client | ✅ |
| Duplicate proof → `DuplicateSolution`; work above the target → `InsufficientWork`; unopened epoch → `EpochNotOpen` | ✅ exact custom errors |
| Gas for deployment, submit (first/repeat), openEpoch, verification alone | ✅ measured, see §2–3 |
| Full GPU mining E2E on a **local fork** of mainnet (chain id 56, real state, dev key, nothing leaves the machine) | see §9 |

Not possible without deploying: sustained public-node behaviour under real mining load, explorer and
indexer visibility, third parties interacting with the contract, and real finality and censorship conditions.

## 2. Deployment cost (current mainnet conditions)

Gas price 0.05 gwei, block gas limit 80M, ~0.45 s blocks, finalized lag 1 block. BNB ≈ $450
(CoinGecko 449.98 / Coinbase 449.75).

| Item | Gas | BNB | USD |
|---|---|---|---|
| One deployment (ProofMining + its ProofToken) | 2,949,808 (estimate; 2,925,546 measured on the mainnet fork) | 0.000147 | ≈ $0.066 |
| Plan B deploys two instances (primary + replay target) | ≈ 5.9M | 0.000295 | ≈ $0.13 |

## 3. Cost per mining proof

| Transaction | Gas (BSC client) | BNB | USD |
|---|---|---|---|
| `submit`, first proof of an account in an epoch | 1,133,480 | 0.0000567 | ≈ $0.026 |
| `submit`, repeat proof | 1,047,302 | 0.0000524 | ≈ $0.024 |
| verification alone (incl. 21k base) | 984,827 | 0.0000492 | ≈ $0.022 |
| `openEpoch` (first opening) | 100,851 | 0.0000050 | ≈ $0.002 |
| `claimMany` (1–2 epochs; local measurement) | ~118k–136k | ~0.0000068 | ≈ $0.003 |

At 4 proofs per epoch and 1 h epochs, a solo miner pays ≈ $2.4/day in gas. That only makes economic sense
if their reward is worth more, which is why pools and relayers matter for small miners.

## 4. Financial exposure from incorrect reward calculations

- **The contracts hold no BNB or third-party assets.** `ProofMining` only mints its own token and
  `ProofToken` only holds balances, so no BNB or user funds can be drained through them.
- **Supply is hard-bounded** by `ERC20Capped`, independently of the accounting: total supply can never
  exceed `cap = 2 × initialEpochReward × halvingInterval`, even if the accounting had a bug.
- **What a reward bug could do:** misallocate emissions between miners (worst case, the whole emission of
  the affected epochs), or block claims (rewards stuck forever, with no admin to rescue them). It cannot
  mint above the cap.
- **Plan B quantified:** cap = **2 tPROOF in total**, worth nothing, with no liquidity and no sale. Maximum
  financial exposure is therefore the BNB spent on gas (planned ≈ 0.002 BNB ≈ $0.90, hard-capped at
  0.01 BNB ≈ $4.50), plus the deployer hot-wallet balance if its key leaked (currently 0.0647 BNB ≈ $29;
  the key sits in plaintext in `.env`).
- Third parties could mine the test contract. They would spend their own gas for a worthless token, so it
  must be announced as a test.
- **For a real $PROOF launch**, the exposure is the market value of every future emission. That is why the
  launch requires an audit.

## 5. Risks of immutable contracts without an upgrade path

- No pause, no admin and no fix. A bug found after deployment means deploying a new contract; the old
  token and its holders remain forever, and the two can be confused.
- A verification bug that accepted invalid proofs would let anyone mint the whole remaining emission
  (bounded by the cap).
- Parameters are permanent: epoch length, table size N (no growth schedule), difficulty floor, emission
  curve, token name and symbol.
- There is no response to ASIC/FPGA emergence, because the algorithm cannot be changed.
- An accounting bug that blocks claims would lock rewards permanently.
- **Upside:** immutability is what makes issuance trustless, since nobody (including the team) can change
  the rules. For a real launch, consider a deliberately limited, timelocked migration path; that is a
  design decision for you.

## 6. Are the current token and emission parameters safe to launch?

- **Real $PROOF: no.** Every preset uses placeholder parameters: 5-minute epochs, 100 PROOF per epoch, an
  arbitrary halving interval, an implied cap of 20M, N fixed at 2^26. Your own rule is "no premature
  tokenomics decisions". There is deliberately **no $PROOF mainnet preset**, and the deploy tool refuses
  every preset on chain 56 except the test one.
- **`mainnet-test`: yes, as a test.** "ProofMint Test" / `tPROOF`; 1 tPROOF in epoch 0, halving every
  epoch, so the cap is 2 tPROOF and emission is negligible within hours; difficulty floor 2^26; start
  delayed by 150 s.

## 7. Is the deployment script safe for mainnet?

**Before this review: no.** These problems were found and fixed (each is covered by
`tests/test_deploy_safety.py`):

| Problem | Fix |
|---|---|
| Any preset could be deployed to any chain (e.g. `devnet`, with difficulty floor 1, to mainnet) | chain/preset allowlist: chain 56 accepts only `mainnet-test` |
| No confirmation and no dry run | `--confirm-chain 56` required on non-local chains; `--dry-run` estimates and signs nothing |
| No spending limit | `--max-cost-bnb` (default 0.005); refuses if mainnet gas price > 1 gwei |
| Silently overwrote deployment records | refuses if the record exists (`--force` to override) |
| The fork replay experiment signed with the real key and chain id 56, creating mainnet-valid signatures locally | forks are signed with anvil's public dev key only |
| BSC block headers crashed web3 (POA extraData) | middleware added in miner, deployer, auditor and E2E script |
| The mainnet audit RPC didn't serve `eth_getLogs` | public BSC seeds refuse `eth_getLogs` entirely; use `1rpc.io/bnb` with 50-block windows |

Still true after the fixes: the key is a hot key in a plaintext file (acceptable for a ≤0.065 BNB test
wallet; not acceptable for a launch, which should use a hardware wallet or multisig), and the script
cannot verify source code on BscScan (it needs an API key, or Sourcify).

## 8. Is an external security audit required before deployment?

- **Real $PROOF: yes, mandatory.** That means the Yul verifier and precompile usage, accounting and
  rounding, epoch and challenge logic, immutability decisions, and an economic review. The internal
  Step 1 review is not a substitute.
- **Plan B test token: not required.** The exposure is bounded to gas, the token is worthless and
  clearly labelled, and four independent implementations plus the BSC client itself agree on the
  verifier.

## Plan A — Mainnet infrastructure testing without deployment or issuance (executed)

1. `python tools/mainnet_readonly_checks.py`: identity, precompile, verifier on the BSC client, `submit`
   acceptance and rejections, gas. **Passed.**
2. A local fork of mainnet (chain id 56) with the dev key: deploy the `mainnet-test` preset with the real
   CLI interlocks, GPU-mine two addresses at two difficulty levels across epochs with `finalized` job reads,
   then claim and run the independent audit. See §9.
3. Deploy-tool interlock tests against a local chain id 56 stand-in. **Passed.**

## Plan B — Mainnet deployment with explicitly limited exposure (executed; see MAINNET_TEST.md)

**Hard limits:** preset `mainnet-test` only (tPROOF, cap 2 tPROOF); total spend ≤ 0.01 BNB (script cap);
gas price ≤ 1 gwei; no liquidity, no sale, no marketplace; no other contracts.

1. Run `tools/testnet_e2e.py --network mainnet preflight`. It checks:
   - contracts are identical to the committed code and `.env` is ignored;
   - chain 56 and the genesis hash on two operators;
   - the deployer is funded.
2. `deploy`: deploys instance A plus replay target B (identical config and start time), then verifies the
   on-chain bytecode of all four contracts against the build.
3. `replay`: mines one real GPU proof and withholds it. Then:
   - fork control on chain 56 → accepted;
   - fork with chain id 31337 → `InsufficientWork`;
   - real submission to B → `InsufficientWork`;
   - real submission to A → accepted;
   - real duplicate → `DuplicateSolution`.
4. Mine about 25 minutes on mainnet for addresses A and B at two difficulty levels, across at least
   3 epochs.
5. `claim` for both addresses, then run `verify` (independent reward and balance computation and a gas
   comparison) and `reference.audit --js` against public mainnet data.
6. Record every address and transaction hash in `docs/TESTNET.md` (renamed to a mainnet test record), and
   announce the contracts as a worthless test.

**Abort conditions:** any failed gate, any unexpected revert, any unexpected rejection, spend approaching
the cap, gas price above 1 gwei, or an audit failure. Stop and report; never bypass.

## 9. Local mainnet-fork GPU run (Plan A step 2)

Setup: anvil fork of BSC mainnet at block ~138.12M, chain id 56, signed only with anvil's public dev key;
nothing was sent to the real network. Deployed through the real CLI with interlocks:
`deploy.py --preset mainnet-test --confirm-chain 56`. Jobs were read at the `finalized` tag. GTX 1660 SUPER.

**First attempt: FAILED, and this was reported, not bypassed.** The GPU found 9 valid proofs but 0 were
accepted: 2 transactions reverted after ~91k–108k gas, and 3 proofs went stale while inclusion stalled.
Root cause: the fork lazily loads the BLAKE2b precompile's (`0x09`) account from the upstream public node,
and after about a minute that node had pruned the fork block's state (`missing trie node`). The
precompile call failed, so `Autolykos2` reverted. This is a property of forking from a non-archive node,
not of the contracts. The real BSC client executed `submit()` correctly in §1. Fix: touch `0x09`
immediately after the fork starts (`warm_fork()` in `tools/testnet_e2e.py`).

**Second attempt (warmed fork): PASSED.**

| Metric | Result |
|---|---|
| Proofs found / accepted / rejected / stale | 15 / 15 / 0 / 0 |
| Beneficiaries | 2 (`0xdadc…1CFd`, `0xe7a8…AD9a`) |
| Difficulty levels | phase 1 ≈ 3.53×10⁹ (4 per epoch target), phase 2 ≈ 1.18×10⁹ (12 per epoch target) |
| Epoch transitions | epoch 0 → 1 opened by the miner with `finalized` reads |
| Claims | A +0.647693094539901492 tPROOF, B +0.852306905460098506 tPROOF |
| Supply | 1.499999999999999998 tPROOF (epoch 0: 1, epoch 1: 0.5, minus 2 wei dust); cap 2 |
| Audit (`--js`, 50-block log windows) | 174 checks passed; 15 hits independently recomputed in JavaScript |
| GPU | 46.9–47.3 MH/s, 96–104 W, peak 75 °C, VRAM 2.85 of 6 GiB |

Gas on the fork compared with the real BSC client:

| Transaction | Fork (revm) | BSC client (estimate) |
|---|---|---|
| deploy | 2,925,546 | 2,949,808 |
| submit, first in epoch | 1,089,533 – 1,123,733 | 1,133,480 |
| submit, repeat | 1,038,221 – 1,055,345 | 1,047,302 |
| claimMany (2 epochs) | 118,405 – 135,517 | — |
