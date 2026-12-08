# ProofMint

GPU proof-of-work mining for **$PROOF**, verified and settled entirely on BNB Smart Chain.

**Mine. Inscribe. Trade.**

- Miners run **Autolykos v2**, a memory-bound GPU algorithm, on their own GPUs (OpenCL on any vendor; CUDA on NVIDIA).
- Every proof is **verified on-chain** (~1.05–1.12M gas) using BSC's BLAKE2b precompile. No operator, pool or server can mint.
- Emission is **time-based and capped**: each epoch's fixed reward is split pro rata by verified work.
- Rewards can be taken as PROOF or as **mining lots**: transferable ERC-721 receipts, each fully backed by and redeemable once for a fixed amount of PROOF.
- Every proof, challenge, claim, lot and mint can be re-derived by an **independent auditor** from public chain data.

> **Status: pre-launch.** The features above are implemented in this repository and tested on local
> chains. **$PROOF has not launched.** The only public deployment is a bounded BSC mainnet test of an
> earlier, lot-free version using a worthless test token (tPROOF; see
> [docs/MAINNET_TEST.md](docs/MAINNET_TEST.md)). The contracts have **not had an external security audit**,
> which is required before any real launch. They are immutable and have no admin keys. Use at your own
> risk; see `LICENSE`. Exact per-component status: [docs/STATUS.md](docs/STATUS.md).

## What is implemented

| Area | Status |
|---|---|
| Autolykos v2 GPU miner (OpenCL default, CUDA optional, multi-device) | Implemented; OpenCL 47.2 MH/s and CUDA 39.4 MH/s measured on a GTX 1660 SUPER |
| On-chain proof verification, epochs, emission, claims (`ProofMining`, `ProofToken`) | Implemented; tested; earlier version exercised on BSC mainnet with tPROOF |
| Mining lots: ERC-721, issuance from verified entitlement, redemption, direct withdrawal (`MiningLots`) | Implemented; tested locally; not deployed |
| P2P marketplace: PROOF order book (`ProofMarket`), lot listings and any-lot bids (`LotMarket`), fee treasury | Implemented; unit, invariant and reentrancy tests; not deployed |
| Mining pool with non-custodial Merkle payouts (`pool/`, `PoolPayout`) | Implemented; tested locally |
| Independent auditor (proofs, challenges, claims, lots, supply) | Implemented; mutation-tested |
| Indexer, public API, AI mining assistant | Implemented; integration-tested against real chain activity |
| Web app (`web/`): network, explorer, PROOF order book, lot market, portfolio (claims, lots), mining guide | Implemented; browser end-to-end test (headless Chrome, every action checked on-chain) |
| Hosting: one container (indexer + API + web) on Railway | Live preview: https://proofmint-web-production.up.railway.app (BNB Chain mainnet *test* deployment, tPROOF, no value) |

## Planned launch parameters

These are verified against the contracts by `contracts/test/LaunchParameters.t.sol`.

| Parameter | Value |
|---|---|
| Max supply | 21,000,000 PROOF cap, all of it issued through mining (no premine). Total mintable: 20,999,999.99999999999937 (halving round-down) |
| Mining fee | 2% of every claimed reward to the treasury wallet; miners receive 98%. Fixed in the contract, at most 10% by construction |
| Epoch | 1 hour, plus a 10-minute submission grace |
| Epoch reward | 300 PROOF, halving every 35,000 epochs (~3.99 years); year 1: 2,629,800 PROOF if every epoch is mined |
| Mining lot | **10 PROOF, a placeholder** (not final; set together with the tokenomics) |
| PoW table | Autolykos v2, N = 2^26 (2 GiB; GPUs with 4 GB+) |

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
