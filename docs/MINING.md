# Mining $PROOF

Mining opens **2026-12-09 08:30:00 UTC** on BNB Smart Chain. ProofMining: `0x74eC26c1f524AbB1b0CAa635d86ba8D100F48961`, PROOF token: `0xa3136680759A14bc433857325A542428F9B4eE51`.
Use miner **1.0.1 or later**: earlier releases target retired contracts.

ProofMint is its own proof-of-work competition. You are not mining BNB, and BNB Chain's consensus is unchanged:
your GPU mines Autolykos v2 solutions, and a contract on BNB Smart Chain verifies them and pays PROOF.

Rewards, PROOF's price, profitability and marketplace liquidity are not guaranteed. Mining costs gas and
electricity and may cost more than it earns.

## What you need

- A GPU with 4 GB of video memory or more and an OpenCL driver.
  - Tested: NVIDIA GeForce GTX 1660 SUPER (6 GB), Windows 11, OpenCL.
  - Expected to work, untested: other NVIDIA, AMD and Intel GPUs, rigs with two or more GPUs, and Linux.
  - The miner checks its GPU results against a CPU reference every epoch and stops if they don't match.
  - The memory pre-check and temperature protection work on NVIDIA only.
- About 8 GB of system memory (most drivers mirror the 2 GiB mining table in system memory).
- A **payout address**: a wallet you control and can sign with on BNB Chain (MetaMask, Trust Wallet…).
  - **Never use an exchange deposit address.** Rewards are credited to this address on the ProofMint contracts.
    Moving them into the wallet (Withdraw or Issue lots on the Portfolio page) needs a signature from this address
    and a little BNB for gas (about $0.01).
  - Rewards credited to an address nobody can sign for are lost.
- About 0.005 BNB for the miner's gas wallet: roughly 90 proofs, or about 2 days at the default 2 proofs per hour.

## Windows (ready-to-run)

1. Download `ProofMint-Miner-1.0.4-windows-x64.zip` from the [v1.0.4 release](https://github.com/derivativescalculation/Proofmint/releases/tag/v1.0.4). Check its SHA-256 against
   `SHA256SUMS.txt` (PowerShell: `Get-FileHash .\ProofMint-Miner-*.zip`).
2. Unzip it anywhere and run `ProofMint-Miner.exe`.
3. Enter your payout address, then type it again to confirm.
4. The miner creates a gas wallet on your PC and shows its address. Send about 0.005 BNB (BNB Chain) to it.
5. Mining starts by itself. Before the opening time it waits with a countdown.

Windows SmartScreen or antivirus software may warn about the miner. It is not code-signed, and GPU miners are
often flagged. The source is public; check the SHA-256, or build the package yourself (see "Build the package").

Use one gas wallet per PC. If you copy a configured folder to another PC, delete `proofminer-gas-wallet.env` in the
copy first. Two miners sharing one gas wallet collide on transaction nonces.

Files next to the program:

| File | What it is |
|---|---|
| `proofminer-config.json` | Payout address and options: `devices`, `proofsPerEpoch`, `claimEveryHours`, `skipPreflight`, `maxTemp` (°C, default 83; the miner slows down to stay under it) and `duty` (0.1–1, share of time the GPU mines) |
| `proofminer-gas-wallet.env` | The gas wallet's private key, stored unencrypted. Anyone with this file can spend its BNB. Keep only a little BNB there, never share or upload the file, and don't delete it while it still holds BNB |
| `proofminer-log.jsonl` | Every proof and claim, with transaction hashes |

## Linux (and Windows from source)

These steps are provided but have not yet been tested on Linux hardware.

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

### Laptops and 4 GB GPUs

- The 2 GB table needs about 2.1 GB of free GPU memory. On a 4 GB card, close browsers, games and overlays first,
  or set Windows to run them on the integrated GPU. `nvidia-smi` shows what uses GPU memory.
- Laptop GPUs run hot. At `maxTemp` (default 83 °C) the miner lowers its duty cycle to stay under the limit, and
  it stops completely only 5 °C above. Keeping the laptop plugged in, raised and with clear vents gives more hashrate.

## How rewards work

- Every hour (an epoch), the reward is shared by everyone who submitted valid proofs, in proportion to verified work.
  Miners receive 98%, and 2% goes to the treasury.
- The reward grows with network hashrate: 500 PROOF per hour below 4.5 GH/s, 2,000 from 4.5 GH/s, 20,000 from
  45 GH/s. Mining ends when 21,000,000 PROOF of emission has been assigned to epochs. Epochs nobody mines
  are never minted, so the final supply can be lower.
- The miner claims finished epochs automatically every 6 hours (about $0.01 of gas per claim, paid by the gas
  wallet). Claimed rewards are credited to your payout address on the lots contract and appear on the site's
  Portfolio page. Connect the payout wallet there to withdraw them as PROOF or issue mining lots (10 PROOF each).
- The miner chooses its difficulty once per epoch, before hashing. The difficulty is part of the job, so a
  solution counts only at that difficulty.

## Gas

Mining itself is free. Gas is paid only to submit a proof (about 0.00006 BNB) and to claim (about 0.00002 BNB).
Fewer proofs per hour means less gas for the same expected reward. Set `proofsPerEpoch` in the config.

## Build the package

```sh
python -m venv .venv-build
.venv-build/Scripts/pip install pyinstaller pyopencl numpy nvidia-ml-py "web3>=7,<8" eth-abi eth-account
.venv-build/Scripts/python tools/build_miner.py --version 1.0.4
```
