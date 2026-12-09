# Mining $PROOF

Mining opens **2026-12-11 02:39:20 UTC** on BNB Smart Chain. ProofMining: `0xB641f0Dc5bb0672843F9e4a24fcf5827944D16CC`.

## What you need

- A GPU with 4 GB of video memory or more and a current driver (NVIDIA, AMD or Intel; the miner uses OpenCL).
- About 8 GB of system memory (the 2 GiB mining table is mirrored in system memory by most drivers).
- Your own wallet address for rewards (MetaMask, Trust, OKX…). It needs no BNB.
- About 0.005 BNB for gas: roughly 90 proofs, or about 2 days at the default 2 proofs per hour.

## Windows (ready-to-run)

1. Download `ProofMint-Miner-<version>-windows-x64.zip` from the GitHub release page. Check its SHA-256 against
   `SHA256SUMS.txt` (PowerShell: `Get-FileHash .\ProofMint-Miner-*.zip`).
2. Unzip it anywhere and run `ProofMint-Miner.exe`.
3. Enter your payout address.
4. The miner creates a gas wallet on your PC and shows its address. Send about 0.005 BNB (BNB Chain) to it.
5. Mining starts by itself. Before the opening time it waits with a countdown.

Windows SmartScreen or antivirus software may warn about an unsigned miner. That is common for GPU miners;
the source is public, and you can build the package yourself (see "Build the package").

Files next to the program:

| File | What it is |
|---|---|
| `proofminer-config.json` | Payout address and options (`devices`, `proofsPerEpoch`, `claimEveryHours`, `skipPreflight`) |
| `proofminer-gas-wallet.env` | The gas wallet's private key. Keep it private, and keep only a little BNB on that wallet |
| `proofminer-log.jsonl` | Every proof and claim, with transaction hashes |

## Linux (and Windows from source)

```sh
git clone https://github.com/derivativescalculation/Proofmint && cd Proofmint
python3 -m venv .venv && . .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r miner/requirements.txt
export PYTHONPATH="$PWD:$PWD/miner"                    # PowerShell: $env:PYTHONPATH="$PWD;$PWD\miner"
python -m proofminer devices                            # needs an OpenCL driver (NVIDIA driver, ROCm, or intel-opencl-icd)
python -m proofminer selftest                           # GPU results must match the reference
python -m proofminer.app                                # same first-run setup as the Windows package
```

On Linux, install the vendor OpenCL runtime first: `nvidia-driver-*` (NVIDIA), ROCm OpenCL (AMD) or
`intel-opencl-icd` (Intel). `clinfo` should list your GPU.

## How rewards work

- Every hour (an epoch), the reward is shared by everyone who submitted valid proofs, in proportion to verified work.
  Miners receive 98%, and 2% goes to the treasury.
- The reward grows with network hashrate: 500 PROOF per hour below 4.5 GH/s, 2,000 from 4.5 GH/s, 20,000 from
  45 GH/s. Mining ends when 21,000,000 PROOF have been issued.
- The miner claims finished epochs automatically every 6 hours (about $0.01 of gas per claim). Claimed rewards
  appear on the site's Portfolio page. Withdraw them as PROOF there, or keep them as mining lots (10 PROOF each).

## Gas

Mining itself is free. Gas is paid only to submit a proof (about 0.00006 BNB) and to claim (about 0.00002 BNB).
Fewer proofs per hour means less gas for the same expected reward. Set `proofsPerEpoch` in the config.

## Build the package

```sh
python -m venv .venv-build
.venv-build/Scripts/pip install pyinstaller pyopencl numpy nvidia-ml-py "web3>=7,<8" eth-abi eth-account
.venv-build/Scripts/python tools/build_miner.py --version 1.0.0
```
