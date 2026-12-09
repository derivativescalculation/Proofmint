"""ProofMint Miner, ready-to-run edition (the downloadable package's entry point).

First run: creates a small gas wallet on this computer (saved next to the program, never shown) that pays the
BNB fees for your proofs and claims, and asks for your payout address. After that it just mines. Rewards are
credited to your payout address on the ProofMint contracts and claimed automatically; moving them into the
wallet (Withdraw on the Portfolio page) needs a signature from the payout address.

Advanced use: any command-line arguments are passed straight to the full miner CLI, for example
`ProofMint-Miner.exe devices`, `ProofMint-Miner.exe selftest` or `ProofMint-Miner.exe --backend opencl mine ...`.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from .payout import PAYOUT_WARNING, PayoutError, check_payout, is_unchecksummed
from .safety import mask_url, parse_env_value, register_url, restrict_windows_acl, scrub, write_private

LAUNCH = json.loads(Path(__file__).with_name("launch.json").read_text())
MIN_GAS_BNB = 0.0005  # about 9 proofs at 0.05 gwei; we ask for more below
SUGGESTED_BNB = 0.005  # about 90 proofs, i.e. ~2 days at 2 proofs per hour
TITLE = "ProofMint Miner - GPU proof-of-work on BNB Chain"  # plain ASCII: some consoles mangle other characters
KEY_NAME = "PROOFMINT_SUBMITTER_KEY"
CONFIG_FILE, KEY_FILE, LOG_FILE = "proofminer-config.json", "proofminer-gas-wallet.env", "proofminer-log.jsonl"

GAS_WALLET_PER_PC = (f"One gas wallet per PC: two miners sharing a gas wallet collide on every transaction. If you copy "
                     f"this folder to another PC, delete {KEY_FILE} in the copy first; the miner there creates its own.")


def base_dir() -> Path:
    """Folder that holds the program: config and the gas wallet live next to it."""
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()


def say(msg: str = "") -> None:
    print(msg, flush=True)


def owns_console() -> bool:
    """True when this process is alone in its console, i.e. Windows opened a window just for it (double-click).
    Run from an existing terminal, the terminal stays open by itself and no pause is wanted."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        procs = (ctypes.c_uint * 4)()
        return ctypes.windll.kernel32.GetConsoleProcessList(procs, 4) <= 1
    except Exception:
        return True


def pause_if_frozen() -> None:
    """The packaged miner, started by double-click, runs in its own console window: keep it open so the last
    messages can be read."""
    if getattr(sys, "frozen", False) and owns_console():
        try:
            input("\nPress Enter to close.")
        except (EOFError, KeyboardInterrupt, OSError, RuntimeError):
            pass


def _same_address(a: str, b: str) -> bool:
    norm = lambda s: s.strip().lower().removeprefix("0x")
    return norm(a) == norm(b)


def _confirm(addr_text: str, ask) -> bool:
    if is_unchecksummed(addr_text):
        say("This address has no capital letters (no checksum), so a typing mistake would go unnoticed.")
    again = ask("Type the address again to confirm: ").strip()
    if _same_address(again, addr_text):
        return True
    say("The two addresses differ. Please start again.")
    return False


def ask_payout(forbidden: dict[str, str], get_code, ask=input) -> str:
    """Asks for the payout address until a usable one is entered twice. Refuses the zero address, the protocol
    contracts, the gas wallet and any address with contract code."""
    say("Where should your PROOF rewards go?")
    say(PAYOUT_WARNING)
    say()
    while True:
        a = ask("Payout address (0x...): ").strip()
        try:
            addr = check_payout(a, forbidden, get_code)
        except PayoutError as exc:
            say(str(exc))
            continue
        except Exception as exc:  # RPC trouble while looking up contract code
            say(f"Could not check the address on BNB Chain ({scrub(str(exc))[:120]}). Check your internet connection "
                f"and try again.")
            continue
        if _confirm(a, ask):
            return addr


def payout_from_config(value: str, forbidden: dict[str, str], get_code, ask=input, interactive: bool = True) -> str:
    """Validates a payout address read from the config file. Raises PayoutError when it must not be used.
    An address without checksum must be confirmed by typing it again (impossible without a console)."""
    addr = check_payout(str(value), forbidden, get_code)
    if is_unchecksummed(str(value)):
        if not interactive:
            raise PayoutError("it is written without capital letters (no checksum), so a typo cannot be detected. "
                              "Copy it from your wallet app")
        say(f"The payout address in {CONFIG_FILE} is {addr}.")
        if not _confirm(str(value), ask):
            raise PayoutError("the confirmation did not match")
    return addr


def load_or_create_gas_key(path: Path) -> str:
    """Returns the gas key from `path`, creating the file (owner-only) on first run. An existing file is never
    overwritten: if it cannot be read, the miner stops and says how to fix it."""
    from eth_account import Account

    path = Path(path)
    if path.exists():
        try:
            key = parse_env_value(path.read_text(encoding="utf-8-sig"), KEY_NAME)
            if key:
                Account.from_key(key)  # validates without printing anything
        except Exception:
            key = None
        if not key:
            raise SystemExit(
                f"{path.name} exists but has no readable {KEY_NAME}=0x... line. The file was not changed, because it "
                f"may hold the key of a gas wallet that still has BNB. Fix the line, or move the file to another "
                f"folder (keep it if that wallet has BNB), then start the miner again.")
        if sys.platform == "win32":
            restrict_windows_acl(path)  # files from older versions inherited the folder's permissions
        else:
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        return key
    key = "0x" + bytes(Account.create().key).hex()
    write_private(path,
                  "# ProofMint gas wallet: pays the BNB fees for submitting proofs and claiming rewards.\n"
                  "# Keep this file private. Only keep a small amount of BNB on this wallet.\n"
                  "# One gas wallet per PC: do not copy this file to another computer.\n"
                  f"{KEY_NAME}={key}\n", exclusive=True)
    return key


def load_config(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(cfg, dict):
            raise ValueError("not a JSON object")
        return cfg
    except (ValueError, OSError) as exc:
        raise SystemExit(f"{path.name} cannot be read ({exc}). Fix it or delete it to start the setup again.")


def save_config(path: Path, cfg: dict) -> None:
    write_private(path, json.dumps(cfg, indent=2))


def _retry(what: str, fn):
    """Calls fn until it succeeds; network trouble is reported and retried every 15 s."""
    while True:
        try:
            return fn()
        except Exception as exc:
            say(f"Cannot {what} ({scrub(str(exc))[:160]}). Check your internet connection; retrying in 15 s.")
            time.sleep(15)


def main() -> None:
    from .__main__ import main as cli

    if len(sys.argv) > 1:  # advanced: full CLI
        cli()
        return
    from eth_account import Account
    from web3 import Web3
    from web3.middleware import ExtraDataToPOAMiddleware

    from .payout import protocol_addresses

    rpc = os.environ.get("PROOFMINT_RPC", LAUNCH["rpc"])
    register_url(rpc)  # provider URLs often contain an API key: only scheme and host are ever shown
    contract = os.environ.get("PROOFMINT_CONTRACT", LAUNCH["contract"])
    d = base_dir()
    cfg_path, key_path = d / CONFIG_FILE, d / KEY_FILE
    say(TITLE)
    say(f"Site: {LAUNCH['site']}\n")
    cfg = load_config(cfg_path)
    key = load_or_create_gas_key(key_path)
    gas_addr = Account.from_key(key).address
    w3 = Web3(Web3.HTTPProvider(rpc, request_kwargs={"timeout": 30}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
    say(f"Network        : {mask_url(rpc)}")
    forbidden = _retry(f"reach {mask_url(rpc)}", lambda: protocol_addresses(w3, contract, gas_addr))
    get_code = w3.eth.get_code
    if cfg.get("payout"):
        try:
            payout = payout_from_config(cfg["payout"], forbidden, lambda a: _retry("check the payout address", lambda: get_code(a)),
                                        interactive=bool(sys.stdin and sys.stdin.isatty()))
        except PayoutError as exc:
            raise SystemExit(f"The payout address in {cfg_path.name} cannot be used: {exc}\n"
                             f"Edit {cfg_path.name} or delete it to enter the address again.")
        if payout != cfg["payout"]:
            cfg["payout"] = payout
            save_config(cfg_path, cfg)
    else:
        cfg["payout"] = ask_payout(forbidden, get_code)
        cfg.setdefault("devices", "all")
        cfg.setdefault("proofsPerEpoch", 2)
        save_config(cfg_path, cfg)
        say(f"Saved to {cfg_path.name}. Edit or delete it to change the payout address.\n")
    say(f"Payout address : {cfg['payout']}")
    say(f"Gas wallet     : {gas_addr}  (file: {key_path.name})")
    say(GAS_WALLET_PER_PC)
    site = LAUNCH["site"].rstrip("/")
    linked = register_rig(site, _retry(f"reach {mask_url(rpc)}", lambda: w3.eth.chain_id), contract, cfg["payout"], key)
    say(f"\nYour dashboard : {site}/#/miner/{cfg['payout']}")
    say(f"Connect wallet : on {site}/#/portfolio connect your payout wallet {cfg['payout']}")
    say("                 (rewards, claims, lots, and this miner's gas wallet with its balance and a Refill button)"
        + ("" if linked else "\n                 This gas wallet shows there after its first proof (the site could not be reached now)."))
    while True:
        bal = _retry(f"reach {mask_url(rpc)}", lambda: w3.from_wei(w3.eth.get_balance(gas_addr), "ether"))
        if bal >= MIN_GAS_BNB:
            break
        say(f"\nThe gas wallet has {bal} BNB. Send about {SUGGESTED_BNB} BNB (BNB Chain) to:\n\n    {gas_addr}\n\n"
            f"or press Refill next to it on the Portfolio page.")
        say("Each proof costs about 0.00006 BNB and each claim about 0.00002 BNB. Waiting for the deposit (Ctrl+C to quit)...")
        while _retry(f"reach {mask_url(rpc)}", lambda: w3.from_wei(w3.eth.get_balance(gas_addr), "ether")) < MIN_GAS_BNB:
            time.sleep(15)
    say(f"Gas balance    : {_retry(f'reach {mask_url(rpc)}', lambda: w3.from_wei(w3.eth.get_balance(gas_addr), 'ether'))} BNB\n")
    os.environ[KEY_NAME] = key
    del key
    sys.argv = ["proofminer", "--backend", cfg.get("backend", "auto"), "mine", "--rpc", rpc, "--contract", contract,
                "--beneficiary", cfg["payout"], "--devices", str(cfg.get("devices", "all")),
                "--submissions-per-epoch", str(cfg.get("proofsPerEpoch", 2)), "--auto-claim",
                "--claim-every", str(cfg.get("claimEveryHours", 6)), "--status-every", "60", "--dashboard", LAUNCH["site"],
                "--max-temp", str(int(min(max(float(cfg.get("maxTemp", 83)), 60), 90))),
                "--duty", str(min(max(float(cfg.get("duty", 1.0)), 0.1), 1.0)),
                "--proof-log", str(d / LOG_FILE)]
    if cfg.get("skipPreflight"):  # advanced: mine even if the memory pre-flight is too cautious for this system
        sys.argv.insert(3, "--skip-preflight")
    cli()


def register_rig(site: str, chain_id: int, contract: str, payout: str, key: str) -> bool:
    """Links this miner's gas wallet to the payout address on the website, so Portfolio lists it (with balance and
    Refill) before the first proof. The gas wallet signs a text message: nothing is sent on-chain, nothing is paid,
    and the key never leaves this PC. Best effort: mining never depends on it."""
    import urllib.request
    from eth_account import Account
    from eth_account.messages import encode_defunct
    from reference.protocol import rig_registration_message
    try:
        acct = Account.from_key(key)
        ts = int(time.time())
        sig = acct.sign_message(encode_defunct(text=rig_registration_message(chain_id, contract, payout, acct.address, ts))).signature
        body = json.dumps({"payout": payout, "gas": acct.address, "time": ts, "signature": "0x" + bytes(sig).hex().removeprefix("0x")}).encode()
        req = urllib.request.Request(f"{site}/api/rigs", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "ProofMint-Miner"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status == 200
    except Exception as exc:
        register_rig.last_error = f"{type(exc).__name__}: {exc}"
        return False


def entry() -> None:
    """Runs the miner. In the packaged program the window always stays open at the end (any exit code), so a
    message explaining why mining stopped can be read."""
    import warnings

    warnings.filterwarnings("ignore", message="Non-empty compiler output")  # pyopencl build chatter
    code = 0
    try:
        main()
    except KeyboardInterrupt:
        say("\nStopped.")
    except SystemExit as exc:
        if isinstance(exc.code, str):
            say(f"\n{scrub(exc.code)}")
            code = 1
        else:
            code = exc.code or 0
    except Exception as exc:  # show the problem instead of a vanishing console window
        say(f"\nError: {scrub(str(exc))}")
        code = 1
    pause_if_frozen()
    sys.exit(code)


if __name__ == "__main__":
    entry()
