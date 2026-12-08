# ProofMint

GPU proof-of-work mining for **$PROOF**, settled and verified entirely on BNB Smart Chain.

Mine. Inscribe. Trade.

- Miners run Autolykos v2, a memory-bound GPU algorithm, on their own GPUs.
- Every proof is **verified on-chain** (~1.1M gas) with the BLAKE2b precompile.
- Rewards are split pro rata per epoch by a contract with a fixed, capped emission schedule.
- No operator, pool or server can mint `$PROOF`.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for decisions and measured feasibility, and
[spec/PROTOCOL.md](spec/PROTOCOL.md) for the exact mining rules.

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
cd contracts && forge test && cd ..           # 14 tests incl. Ergo's official vector
python -m pytest reference                     # reference vs Ergo vectors

export PYTHONPATH="$PWD:$PWD/miner"            # Windows PowerShell: $env:PYTHONPATH="$PWD;$PWD\miner"
python -m proofminer devices
python -m proofminer selftest --ergo           # GPU vs reference + Ergo vector
python -m proofminer bench

anvil --block-time 1 --port 8645 &
PROOFMINT_DEPLOYER_KEY=<anvil key 0> python tools/deploy.py --rpc http://127.0.0.1:8645 --preset devnet
PROOFMINT_SUBMITTER_KEY=<anvil key 1> python -m proofminer mine \
    --rpc http://127.0.0.1:8645 --contract <ProofMining> --beneficiary <your address>
python -m proofminer claim --rpc http://127.0.0.1:8645 --contract <ProofMining> --beneficiary <your address>
python -m reference.audit --rpc http://127.0.0.1:8645 --contract <ProofMining>
```

The miner only needs your **beneficiary address**. `PROOFMINT_SUBMITTER_KEY` is a throwaway
key that pays gas. Never use a wallet holding real funds, and never enter a seed phrase.
