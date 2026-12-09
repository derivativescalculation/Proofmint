"""Builds the downloadable miner: dist/ProofMint-Miner-<version>-<os>-x64.zip plus SHA256SUMS.txt.

    python -m venv .venv-build
    .venv-build/Scripts/pip install pyinstaller pyopencl numpy nvidia-ml-py "web3>=7,<8" eth-abi eth-account
    .venv-build/Scripts/python tools/build_miner.py --version 1.0.0

One-folder build (faster start and fewer antivirus false positives than a single self-extracting exe).
GPU backend: OpenCL (NVIDIA, AMD and Intel drivers ship it). The CUDA backend stays available from source.
"""
from __future__ import annotations

import argparse
import hashlib
import platform
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "ProofMint-Miner"

README = """ProofMint Miner {version}
=========================

Mine $PROOF on BNB Chain with your GPU (NVIDIA, AMD or Intel; 4 GB of video memory or more).

1. Unzip this folder anywhere and run {exe}.
2. First run: enter the address of your own wallet (MetaMask, Trust, OKX...). Rewards go there.
3. The miner creates a small "gas wallet" on this computer and shows its address.
   Send about 0.005 BNB (BNB Chain) to it. That covers the network fee for about 90 proofs.
   The wallet is stored in proofminer-gas-wallet.env next to the program. Keep that file private.
4. Mining starts by itself (it waits if mining has not opened yet).
   Finished epochs are claimed automatically, and rewards appear on the Portfolio page of the site,
   where you can withdraw them as PROOF or keep them as mining lots.

Next runs: just start {exe}. To change the payout address, edit or delete proofminer-config.json.

Advanced: {exe} devices | selftest | bench | --backend opencl mine --help
Site: {site}
Source: https://github.com/derivativescalculation/Proofmint
Check the download against SHA256SUMS.txt from the release page.
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", required=True)
    a = ap.parse_args()
    osname = {"Windows": "windows", "Linux": "linux", "Darwin": "macos"}[platform.system()]
    dist, build = ROOT / "dist", ROOT / "build" / "pyinstaller"
    shutil.rmtree(dist / NAME, ignore_errors=True)
    sep = ";" if osname == "windows" else ":"
    pkg = ROOT / "miner" / "proofminer"
    cmd = [
        sys.executable, "-m", "PyInstaller", str(ROOT / "miner" / "launcher.py"), "--name", NAME, "--onedir", "--console",
        "--noconfirm", "--clean", "--distpath", str(dist), "--workpath", str(build), "--specpath", str(build),
        "--paths", str(ROOT), "--paths", str(ROOT / "miner"),
        "--add-data", f"{pkg / 'kernels'}{sep}proofminer/kernels",
        "--add-data", f"{pkg / 'abi'}{sep}proofminer/abi",
        "--add-data", f"{pkg / 'launch.json'}{sep}proofminer",
        "--collect-all", "pyopencl", "--collect-submodules", "eth_hash", "--collect-submodules", "proofminer",
        "--collect-submodules", "reference", "--copy-metadata", "web3", "--copy-metadata", "eth-account",
        "--exclude-module", "tkinter", "--exclude-module", "pytest", "--exclude-module", "anthropic",
    ]
    subprocess.run(cmd, check=True, cwd=ROOT)
    import json
    site = json.loads((pkg / "launch.json").read_text())["site"]
    exe = f"{NAME}.exe" if osname == "windows" else NAME
    (dist / NAME / "README.txt").write_text(README.format(version=a.version, exe=exe, site=site), encoding="utf-8")
    zpath = dist / f"{NAME}-{a.version}-{osname}-x64.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted((dist / NAME).rglob("*")):
            if f.is_file():
                z.write(f, Path(NAME) / f.relative_to(dist / NAME))
    digest = hashlib.sha256(zpath.read_bytes()).hexdigest()
    (dist / "SHA256SUMS.txt").write_text(f"{digest}  {zpath.name}\n")
    print(f"{zpath} ({zpath.stat().st_size / 1e6:.1f} MB)\nsha256 {digest}")


if __name__ == "__main__":
    main()
