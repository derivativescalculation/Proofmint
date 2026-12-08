# BNB Smart Chain Testnet — Deployment and End-to-End Runbook (Step 2)

Status: **not run.** On 2026-12-08 the owner chose a bounded mainnet test run with a worthless test token
instead of testnet. Results are in [MAINNET_TEST.md](MAINNET_TEST.md). This runbook remains valid for chain 97
(`tools/testnet_e2e.py --network testnet ...`).

## 0. Secrets

- The deployer key is read from the environment variable `PROOFMINT_DEPLOYER_KEY`, or from a
  `PROOFMINT_DEPLOYER_KEY=...` line in `E:\PROOFMINT\.env`. That file is git-ignored; verify with
  `git check-ignore .env`.
- No script prints, logs or writes the key. Only the derived public address is shown.
- The miner signs with `PROOFMINT_SUBMITTER_KEY`. For this test it can be the same testnet-only
  wallet. Beneficiaries are plain addresses; no keys are needed for them.
- Use a wallet that has only ever held testnet BNB.

Budget: deployment ~2.9M gas; each submission ~1.1M gas; each claim ~0.12–0.14M gas. At the testnet
price of 0.1 gwei, 30 submissions + deployment + claims ≈ 0.004 tBNB. Fund it with ≥ 0.05 tBNB from
the official BNB Chain testnet faucet.

## 1. Pre-flight

```powershell
cd E:\PROOFMINT
forge build --root contracts
python tools/check_bsc_precompile.py              # BLAKE2b precompile live on BSC mainnet + testnet
python -m proofminer selftest --vectors           # GPU matches all shared vectors (PYTHONPATH = repo;repo\miner)
```

## 2. Deploy

```powershell
python tools/deploy.py --rpc https://data-seed-prebsc-1-s1.bnbchain.org:8545 --preset testnet-e2e
```

Preset `testnet-e2e`: 300 s epochs, 90 s grace, N = 2^26, floor 2^26, a 100 PROOF test reward, and a
start 60 s after deployment. The record goes to `deployments/97.json`, with the address, tx hash, block,
gas and config.

## 3. Mine (two beneficiaries), claim, audit

```powershell
python -m proofminer mine  --rpc <RPC> --contract <ProofMining> --beneficiary <A>,<B> --rotate-seconds 30 `
       --duration 1500 --proof-log deployments/97-proofs.jsonl
python -m proofminer claim --rpc <RPC> --contract <ProofMining> --beneficiary <A>,<B> --proof-log deployments/97-proofs.jsonl
python -m reference.audit  --rpc <RPC> --contract <ProofMining> --deployment deployments/97.json --js
```

On chain 97 the miner reads jobs at the `finalized` block tag automatically.

## 4. Results

_(filled in after the run: addresses, every transaction hash, balances, audit output, gas compared
with the local chain)_
