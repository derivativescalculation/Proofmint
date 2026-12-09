"""ProofMint Miner, ready-to-run edition (the downloadable package's entry point).

First run: asks for your payout address and creates a small gas wallet on this computer (saved next to
the program, never shown) that pays the BNB fees for your proofs and claims. After that it just mines.
Rewards always go to your payout address and are claimed automatically.

Advanced use: any command-line arguments are passed straight to the full miner CLI, for example
`ProofMint-Miner devices`, `ProofMint-Miner selftest` or `ProofMint-Miner --backend opencl mine ...`.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

LAUNCH = json.loads(Path(__file__).with_name("launch.json").read_text())
MIN_GAS_BNB = 0.0005  # about 9 proofs at 0.05 gwei; we ask for more below
SUGGESTED_BNB = 0.005  # about 90 proofs, i.e. ~2 days at 2 proofs per hour


def base_dir() -> Path:
    """Folder that holds the program: config and the gas wallet live next to it."""
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()


def say(msg: str = "") -> None:
    print(msg, flush=True)


def pause_and_exit(code: int = 1) -> None:
    if getattr(sys, "frozen", False) and sys.stdin and sys.stdin.isatty():
        input("\nPress Enter to close.")
    sys.exit(code)


def ask_payout() -> str:
    from web3 import Web3

    say("Where should your PROOF rewards go?")
    say("Enter the BNB Chain address of your own wallet (MetaMask, Trust, OKX...). It does not need any BNB.")
    while True:
        a = input("Payout address (0x...): ").strip()
        if Web3.is_address(a):
            return Web3.to_checksum_address(a)
        say("That is not a valid address. It starts with 0x and has 42 characters.")


def load_or_create_gas_key(path: Path) -> str:
    from eth_account import Account

    if path.is_file():
        for line in path.read_text().splitlines():
            if line.startswith("PROOFMINT_SUBMITTER_KEY="):
                return line.split("=", 1)[1].strip()
    key = "0x" + bytes(Account.create().key).hex()
    path.write_text(
        "# ProofMint gas wallet: pays the BNB fees for submitting proofs and claiming rewards.\n"
        "# Keep this file private. Only keep a small amount of BNB on this wallet.\n"
        f"PROOFMINT_SUBMITTER_KEY={key}\n")
    return key


def main() -> None:
    from .__main__ import main as cli

    if len(sys.argv) > 1:  # advanced: full CLI
        cli()
        return
    from eth_account import Account
    from web3 import Web3
    from web3.middleware import ExtraDataToPOAMiddleware

    rpc = os.environ.get("PROOFMINT_RPC", LAUNCH["rpc"])
    contract = os.environ.get("PROOFMINT_CONTRACT", LAUNCH["contract"])
    d = base_dir()
    cfg_path, key_path = d / "proofminer-config.json", d / "proofminer-gas-wallet.env"
    say("ProofMint Miner · GPU proof-of-work on BNB Chain")
    say(f"Site: {LAUNCH['site']}\n")
    cfg = json.loads(cfg_path.read_text()) if cfg_path.is_file() else {}
    if not cfg.get("payout"):
        cfg["payout"] = ask_payout()
        cfg.setdefault("devices", "all")
        cfg.setdefault("proofsPerEpoch", 2)
        cfg_path.write_text(json.dumps(cfg, indent=2))
        say(f"Saved to {cfg_path.name}. Edit or delete it to change the payout address.\n")
    key = load_or_create_gas_key(key_path)
    gas_addr = Account.from_key(key).address
    w3 = Web3(Web3.HTTPProvider(rpc, request_kwargs={"timeout": 30}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
    say(f"Payout address : {cfg['payout']}")
    say(f"Gas wallet     : {gas_addr}  (file: {key_path.name})")
    while True:
        try:
            bal = w3.from_wei(w3.eth.get_balance(gas_addr), "ether")
        except Exception as exc:
            say(f"Cannot reach {rpc} ({exc}). Check your internet connection; retrying in 15 s.")
            time.sleep(15)
            continue
        if bal >= MIN_GAS_BNB:
            break
        say(f"\nThe gas wallet has {bal} BNB. Send about {SUGGESTED_BNB} BNB (BNB Chain) to:\n\n    {gas_addr}\n")
        say("Each proof costs about 0.00006 BNB and each claim about 0.00002 BNB. Waiting for the deposit (Ctrl+C to quit)...")
        while w3.from_wei(w3.eth.get_balance(gas_addr), "ether") < MIN_GAS_BNB:
            time.sleep(15)
    say(f"Gas balance    : {w3.from_wei(w3.eth.get_balance(gas_addr), 'ether')} BNB\n")
    os.environ["PROOFMINT_SUBMITTER_KEY"] = key
    del key
    sys.argv = ["proofminer", "--backend", cfg.get("backend", "auto"), "mine", "--rpc", rpc, "--contract", contract,
                "--beneficiary", cfg["payout"], "--devices", str(cfg.get("devices", "all")),
                "--submissions-per-epoch", str(cfg.get("proofsPerEpoch", 2)), "--auto-claim",
                "--claim-every", str(cfg.get("claimEveryHours", 6)), "--status-every", "60",
                "--proof-log", str(d / "proofminer-log.jsonl")]
    if cfg.get("skipPreflight"):  # advanced: mine even if the memory pre-flight is too cautious for this system
        sys.argv.insert(3, "--skip-preflight")
    cli()


def entry() -> None:
    import warnings

    warnings.filterwarnings("ignore", message="Non-empty compiler output")  # pyopencl build chatter
    try:
        main()
    except KeyboardInterrupt:
        say("\nStopped.")
    except SystemExit as exc:  # e.g. the memory pre-flight refused: keep the window open so it can be read
        if exc.code not in (None, 0):
            if isinstance(exc.code, str):
                say(f"\n{exc.code}")
            pause_and_exit(1)
        raise
    except Exception as exc:  # show the problem instead of a vanishing console window
        say(f"\nError: {exc}")
        pause_and_exit(1)


if __name__ == "__main__":
    entry()
