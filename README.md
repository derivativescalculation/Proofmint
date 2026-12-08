# ProofMint

GPU proof-of-work mining for **$PROOF**, settled and verified entirely on BNB Smart Chain.

Mine. Inscribe. Trade.

- Miners run Autolykos v2, a memory-bound GPU algorithm, on their own GPUs.
- Every proof is **verified on-chain** (~1.1M gas) with the BLAKE2b precompile.
- Rewards are split pro rata per epoch by a contract with a fixed, capped emission schedule.
- No operator, pool or server can mint `$PROOF`.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for decisions and measured feasibility,
[spec/PROTOCOL.md](spec/PROTOCOL.md) for the exact mining rules,
[docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md) for the Step 1 review, [docs/DECISIONS.md](docs/DECISIONS.md)
for the decision log, and [docs/TESTNET.md](docs/TESTNET.md) for the BSC testnet runbook.

> Prototype. Not audited. Testnet/devnet only. Emission parameters are placeholders.

## Layout

```
contracts/   Foundry: ProofToken (capped BEP-20), ProofMining (epochs, verification, claims),
             lib/Autolykos2.sol (on-chain PoW verifier)
miner/       ProofMint Miner prototype: OpenCL GPU kernel + Python host, NVML telemetry
reference/   Python reference PoW, job format, and an independent on-chain auditor
tools/       Deployment script
spec/        Protocol specification
docs/        Architecture, feasibility, threat model
```

## Quick start (local chain)

Requirements: Foundry, Python 3.11+, a GPU with an OpenCL driver and ≥4 GB VRAM.

```bash
pip install -r miner/requirements.txt
git submodule update --init --recursive
cd contracts && forge test && cd ..           # unit, fuzz, invariant, negative, shared-vector tests
python -m pytest reference tests               # reference vectors + anvil integration incl. auditor mutation tests
node tools/js-verifier/verify-vectors.mjs      # independent JavaScript implementation vs shared vectors
(cd contracts && PROOFMINT_FFI=true forge test --ffi --match-test differential)   # Solidity vs Python fuzz

export PYTHONPATH="$PWD:$PWD/miner"            # Windows PowerShell: $env:PYTHONPATH="$PWD;$PWD\miner"
python -m proofminer devices
python -m proofminer selftest --vectors        # GPU vs reference + every shared vector
python -m proofminer bench

anvil --block-time 1 --port 8645 &
PROOFMINT_DEPLOYER_KEY=<anvil key 0> python tools/deploy.py --rpc http://127.0.0.1:8645 --preset devnet
PROOFMINT_SUBMITTER_KEY=<anvil key 1> python -m proofminer mine \
    --rpc http://127.0.0.1:8645 --contract <ProofMining> --beneficiary <your address>
python -m proofminer claim --rpc http://127.0.0.1:8645 --contract <ProofMining> --beneficiary <your address>
python -m reference.audit --rpc http://127.0.0.1:8645 --contract <ProofMining> --deployment deployments/31337.json --js
```

The miner only needs your **beneficiary address** (or several, comma-separated). Keys are read from
environment variables, or from a git-ignored `.env` file, and are never printed:
`PROOFMINT_SUBMITTER_KEY` (a throwaway key that pays gas) and `PROOFMINT_DEPLOYER_KEY`. Never use a
wallet holding real funds, and never enter a seed phrase.
