# ProofMint

GPU proof-of-work mining for **$PROOF**, verified and settled entirely on BNB Smart Chain.

**Mine. Inscribe. Trade.**

- Miners run **Autolykos v2**, a memory-bound GPU algorithm, on their own GPUs (OpenCL on any vendor; CUDA on NVIDIA).
- Every proof is **verified on-chain** (~1.04–1.12M gas) using BSC's BLAKE2b precompile. No operator, pool or server can mint.
- Emission is **capped and grows with participation**: each epoch's reward (500 / 2,000 / 20,000 PROOF by network hashrate) is split pro rata by verified work.
- Rewards can be taken as PROOF or as **mining lots**: transferable ERC-721 receipts, each fully backed by and redeemable once for a fixed amount of PROOF.
- Every proof, challenge, claim, lot and mint can be re-derived by an **independent auditor** from public chain data.

> **Status: live on BNB Smart Chain mainnet. Mining opened 2026-12-09 08:30:00 UTC.**
> Site: https://proofmint.io · X: [@Proofmintio](https://x.com/Proofmintio). The contracts are immutable, have no admin keys,
> and are source-verified on Sourcify. They have **not had an external security audit** (owner decision,
> docs/DECISIONS.md D-018). Use at your own risk; see `LICENSE`.
> Status per component: [docs/STATUS.md](docs/STATUS.md).

| Contract (BSC, chain 56) | Address |
|---|---|
| ProofMining | `0x74eC26c1f524AbB1b0CAa635d86ba8D100F48961` |
| ProofToken ($PROOF) | `0xa3136680759A14bc433857325A542428F9B4eE51` |
| MiningLots (PMLOT) | `0x2E7c3a6e624Cf6042A61Bb21Bb760dB1663927d8` |
| Treasury | `0x14beb6642143f488d4C0BFD802B578B010eFF276` |
| ProofMarket | `0xA2Cc4d143243Ee087Dc573f228c898f2b96d9F92` |
| LotMarket | `0x8a8F25f9E4b96F9ED2A5eBD1bB82C2e87E0eA303` |

**Retired, do not use.** Three earlier deployments were replaced before mining opened. They are immutable and can't be
switched off, so they still open at their own start times. Any "PROOF" from them is not the project's token.

| Retired | ProofMining | Token | Why | Record |
|---|---|---|---|---|
| v1 | `0x482601DC3B0f69837CEDDaE374ea68A6Bb56Dd24` | `0x77aC458C5a0Ec8F7186f606c8bae7BE508aad7C9` | Emission changed to participation tiers (D-020) | [56-system-retired-v1.json](deployments/56-system-retired-v1.json) |
| v2 | `0xB641f0Dc5bb0672843F9e4a24fcf5827944D16CC` | `0x4E189932E1415b6C6280a1071a11DB06604c8842` | Job header did not commit to the difficulty (D-022) | [56-system-retired-v2.json](deployments/56-system-retired-v2.json) |
| v3 | `0x16D3Ff46e0F4E86D0f9Fe83565218173Fcb2D94C` | `0xeC9b781D0975A9c578E8409Aa22707fd8ae2a5F5` | Replaced the same day to start mining at once instead of after 48 h (D-023); never announced | [56-system-retired-v3.json](deployments/56-system-retired-v3.json) |

Deployment record: [deployments/56-system.json](deployments/56-system.json). Live verification (creation, wiring, every
parameter, Sourcify exact match, the site's config): [deployments/56-live-verification.json](deployments/56-live-verification.json).
Pre-launch rehearsal on a mainnet fork (same code; v3 start-time setting): [deployments/56-launch-rehearsal-v3.json](deployments/56-launch-rehearsal-v3.json).

## What is implemented

| Area | Status |
|---|---|
| Autolykos v2 GPU miner (OpenCL default, CUDA optional, multi-device) | Implemented; OpenCL 47.2 MH/s and CUDA 39.4 MH/s measured on a GTX 1660 SUPER |
| On-chain proof verification, epochs, emission, claims (`ProofMining`, `ProofToken`) | **Deployed on BSC mainnet** (addresses above); tested; an earlier version was exercised on BSC mainnet with tPROOF |
| Mining lots: ERC-721, issuance from verified entitlement, redemption, direct withdrawal (`MiningLots`) | **Deployed on BSC mainnet**; tested locally and on a mainnet fork |
| P2P marketplace: PROOF order book (`ProofMarket`), lot listings and any-lot bids (`LotMarket`), fee treasury | **Deployed on BSC mainnet**; unit, invariant and reentrancy tests, mainnet-fork rehearsal. The website opens trading 2026-12-16 08:30 UTC |
| Mining pool with non-custodial Merkle payouts (`pool/`, `PoolPayout`) | Implemented; tested locally; not deployed (no official pool, D-019) |
| Independent auditor (proofs, challenges, claims, lots, supply) | Implemented; mutation-tested |
| Indexer, public API, AI mining assistant | Implemented; integration-tested against real chain activity |
| Web app (`web/`): network, explorer, PROOF order book, lot market, portfolio (claims, lots), mining guide | Implemented; browser end-to-end test (headless Chrome, every action checked on-chain) |
| Hosting: one container (indexer + API + web) on Railway | Live: https://proofmint.io (also https://proofmint-web-production.up.railway.app), on the mainnet launch contracts (`/api/config` returns the addresses above) |
| Windows miner package | [Release v1.0.6](https://github.com/derivativescalculation/Proofmint/releases/tag/v1.0.6) with SHA-256 checksums; not code-signed (use 1.0.1 or later; 1.0.0 targets a retired deployment) |

## What has been tested, and what has not

Tested:
- Contracts: 119 Foundry tests (unit, fuzz, invariant, reentrancy, post-hoc difficulty and front-running regressions),
  Slither, and an internal audit (AUDIT_REPORT_2026-12-09.md) whose critical finding was fixed before this deployment (D-022).
- A full-system rehearsal on a fork of BSC mainnet with the exact launch configuration: deploy, GPU mining, claims,
  lots, both markets, indexer, API, web and the independent audit (`tools/launch_rehearsal.py`).
- The web app in headless Chrome against a local chain, with every action checked on-chain: connect, claim, lots
  (issue, withdraw, redeem, send), PROOF orders (market, limit, cancel), lot listings, bids and selling into a bid.
  The browser wallet there is an injected test wallet, not a real wallet extension.
- The packaged Windows miner end to end on a local chain: first-run setup, proofs accepted, auto-claim paid out.
- Live configuration: the site's `/api/config`, the packaged miner and the deployment record name the same contracts.
  Check it yourself: `curl https://proofmint.io/api/config`.

Not yet tested:
- Transactions from real wallet apps (MetaMask, Trust, OKX…) against the live contracts. Mining opens on
  2026-12-09 08:30 UTC and trading on 2026-12-16; before the first claims there is no PROOF to lot or trade.
- GPUs other than a GTX 1660 SUPER, rigs with two or more GPUs, and Linux.
- An external security audit has not been done.

## Launch parameters

These are verified against the contracts by `contracts/test/LaunchParameters.t.sol`.

| Parameter | Value |
|---|---|
| Max supply | 21,000,000 PROOF cap, all of it issued through mining (no premine). Mining ends when the cap is reached |
| Mining fee | 2% of every claimed reward to the treasury wallet; miners receive 98%. Fixed in the contract, at most 10% by construction |
| Epoch | 1 hour, plus a 10-minute submission grace |
| Epoch reward | Grows with network hashrate (set when each epoch opens, from the previous epoch's verified work): 500 PROOF below 4.5 GH/s (about 1–100 GPUs), 2,000 from 4.5 GH/s (about 100–1,000), 20,000 from 45 GH/s (1,000+). No halving |
| Mining lot | 10 PROOF (deployed) |
| PoW table | Autolykos v2, N = 2^26 (2 GiB; GPUs with 4 GB+) |
| Job format | v2: the header commits to chain, contract, epoch, challenge, beneficiary, tip and difficulty |
| Market fees | 0.5% taker fee on both markets, to the Treasury contract; makers pay none ([docs/TRADING.md](docs/TRADING.md)) |

## Documentation

| Document | Content |
|---|---|
| [spec/PROTOCOL.md](spec/PROTOCOL.md) | Exact mining, challenge, difficulty, emission and claim rules |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Architecture and feasibility measurements |
| [docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md) | Internal security review (Q1–Q10), findings and fixes |
| [docs/STATUS.md](docs/STATUS.md) | Implementation status per component |
| [docs/MINING_LOTS_PROPOSAL.md](docs/MINING_LOTS_PROPOSAL.md) | Mining-lot design (approved) and implementation notes |
| [docs/MAINNET_READINESS.md](docs/MAINNET_READINESS.md), [docs/MAINNET_TEST.md](docs/MAINNET_TEST.md) | Mainnet readiness and the bounded mainnet test run (tPROOF) |
| [docs/STEP3_CUDA.md](docs/STEP3_CUDA.md) | GPU backends, measured benchmarks and methodology |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Decision log |
| [docs/DEPLOY_RAILWAY.md](docs/DEPLOY_RAILWAY.md) | Hosting the web app, API and indexer on Railway |
| [docs/GO_LIVE.md](docs/GO_LIVE.md) | Go-live checklist |
| [docs/MINING.md](docs/MINING.md) | How to mine: Windows download, Linux, rewards and gas |
| [docs/TRADING.md](docs/TRADING.md) | The PROOF order book and the lot market: fees, escrow, approvals, risks |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | Launch-day checks and incident runbook |

## Layout

```
contracts/   Foundry: ProofToken (capped BEP-20), ProofMining (epochs, on-chain verification, claims),
             MiningLots (ERC-721 lots), ProofMarket + LotMarket (P2P marketplace), Treasury, PoolPayout,
             lib/Autolykos2.sol (on-chain PoW verifier)
pool/        Mining pool server (share verification, on-chain proofs, Merkle payouts)
indexer/     Chain indexer (SQLite), public API, analytics, mining assistant, container entrypoint (serve.py)
web/         Web app (static, no build step; ethers vendored with an integrity hash)
miner/       GPU miner: OpenCL and CUDA kernels, multi-GPU, telemetry, memory pre-flight
reference/   Python reference PoW, job format, independent auditor
tools/       Deployment, cross-implementation checks, benchmarks, JavaScript verifier
vectors/     Shared Autolykos v2 test vectors (incl. Ergo's official vector)
spec/, docs/ Protocol specification and documentation
```

## Quick start (local chain)

Requirements: Foundry, Python 3.11+, Node.js, and a GPU with ≥4 GB VRAM (OpenCL driver; NVIDIA for CUDA).

```bash
git submodule update --init --recursive
pip install -r miner/requirements.txt            # add cuda-python + nvidia-cuda-nvrtc-cu12 for --backend cuda
cd contracts && forge test && cd ..              # unit, fuzz, invariant and shared-vector tests
python -m pytest reference tests                 # reference vectors + local-chain integration and auditor tests
node tools/js-verifier/verify-vectors.mjs        # independent JavaScript implementation

export PYTHONPATH="$PWD:$PWD/miner"              # PowerShell: $env:PYTHONPATH="$PWD;$PWD\miner"
python -m proofminer devices
python -m proofminer selftest --vectors          # GPU vs reference + every shared vector
python -m proofminer bench

anvil --block-time 1 --port 8645 &
PROOFMINT_DEPLOYER_KEY=<anvil key 0> python tools/deploy.py --rpc http://127.0.0.1:8645 --preset devnet
PROOFMINT_SUBMITTER_KEY=<anvil key 1> python -m proofminer mine \
    --rpc http://127.0.0.1:8645 --contract <ProofMining> --beneficiary <your address>
python -m proofminer claim --rpc http://127.0.0.1:8645 --contract <ProofMining> --beneficiary <your address>
python -m reference.audit --rpc http://127.0.0.1:8645 --contract <ProofMining> --deployment deployments/31337.json --js
```

The miner only needs your **beneficiary address** (or several, comma-separated). The gas-paying submitter
key is read from `PROOFMINT_SUBMITTER_KEY` or from a git-ignored `.env` file, and is never printed. Use a
separate low-balance wallet for it, and never enter a seed phrase into any mining software.

## License

MIT. See [LICENSE](LICENSE).
