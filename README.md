# ProofMint

GPU proof-of-work mining for **$PROOF**, verified and settled entirely on BNB Smart Chain.

**Mine. Inscribe. Trade.**

- Miners run **Autolykos v2**, a memory-bound GPU algorithm, on their own GPUs (OpenCL on any vendor; CUDA on NVIDIA).
- Every proof is **verified on-chain** (~1.05–1.12M gas) using BSC's BLAKE2b precompile. No operator, pool or server can mint.
- Emission is **time-based and capped**: each epoch's fixed reward is split pro rata by verified work.
- Rewards can be taken as PROOF or as **mining lots**: transferable ERC-721 receipts, each fully backed by and redeemable once for a fixed amount of PROOF.
- Every proof, challenge, claim, lot and mint can be re-derived by an **independent auditor** from public chain data.

> **Status:** pre-launch. The smart contracts have **not had an external security audit**. They are
> immutable once deployed and have no admin keys. Use at your own risk; see `LICENSE`.

## Planned launch parameters

| Parameter | Value |
|---|---|
| Max supply | 21,000,000 PROOF, 100% mined (no premine, no team allocation) |
| Epoch | 1 hour, plus a 10-minute submission grace |
| Epoch reward | 300 PROOF, halving every 35,000 epochs (~4 years) |
| Mining lot | 10 PROOF |
| PoW table | Autolykos v2, N = 2^26 (2 GiB; GPUs with 4 GB+) |

## Documentation

| Document | Content |
|---|---|
| [spec/PROTOCOL.md](spec/PROTOCOL.md) | Exact mining, challenge, difficulty, emission and claim rules |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Architecture and feasibility measurements |
| [docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md) | Internal security review (Q1–Q10), findings and fixes |
| [docs/MINING_LOTS_PROPOSAL.md](docs/MINING_LOTS_PROPOSAL.md) | Mining-lot design |
| [docs/MAINNET_READINESS.md](docs/MAINNET_READINESS.md), [docs/MAINNET_TEST.md](docs/MAINNET_TEST.md) | Mainnet readiness and the bounded mainnet test run (tPROOF) |
| [docs/STEP3_CUDA.md](docs/STEP3_CUDA.md) | GPU backends, measured benchmarks and methodology |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Decision log |

## Layout

```
contracts/   Foundry: ProofToken (capped BEP-20), ProofMining (epochs, on-chain verification, claims),
             MiningLots (ERC-721 lots), lib/Autolykos2.sol (on-chain PoW verifier)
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
