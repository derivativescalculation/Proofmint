"""Packaged-miner front end: payout address safety (U-1/M-1), gas-key and config files (M-8), exit behaviour
(M-2), URL masking (M-12d), packaged README and build data (M-4, M-9), requirements split (M-12h).
No GPU and no network: fakes only (the RPC-masking test uses a closed local port)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from eth_account import Account

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "miner"))
sys.path.insert(0, str(ROOT / "tools"))

from proofminer import app, keyenv, safety  # noqa: E402
from proofminer import __main__ as cli  # noqa: E402
from proofminer.payout import (PAYOUT_WARNING, PayoutError, check_payout, is_delegated_eoa,  # noqa: E402
                               is_unchecksummed)

MINING = "0xB641f0Dc5bb0672843F9e4a24fcf5827944D16CC"
TOKEN = "0x1111111111111111111111111111111111111111"
LOTS = "0x2222222222222222222222222222222222222222"
WALLET = Account.create().address  # a fresh EOA, checksummed
FORBIDDEN = {MINING.lower(): "ProofMining contract", TOKEN.lower(): "PROOF token contract",
             LOTS.lower(): "MiningLots contract"}
NO_CODE = lambda a: b""


def _inputs(*answers):
    it = iter(answers)
    return lambda prompt="": next(it)


# -- U-1 / M-1: payout address ----------------------------------------------------------------------
def test_payout_warning_text_is_exact():
    assert PAYOUT_WARNING == (
        "Use a wallet you control and can sign with on BNB Chain (MetaMask, Trust Wallet…). NOT an exchange deposit "
        "address. Your rewards are credited to this address on the ProofMint contracts; moving them into the wallet "
        "(Withdraw on the Portfolio page) needs a signature from this address and a little BNB for gas.")


@pytest.mark.parametrize("bad, why", [
    ("", "No address"),
    ("0x1234", "not a valid address"),
    ("hello", "not a valid address"),
    ("0x" + "0" * 40, "zero address"),
    (MINING, "ProofMining contract"),
    (MINING.lower(), "ProofMining contract"),
    (TOKEN, "PROOF token contract"),
    (LOTS, "MiningLots contract"),
])
def test_check_payout_rejects(bad, why):
    with pytest.raises(PayoutError, match=why):
        check_payout(bad, FORBIDDEN, NO_CODE)


def test_check_payout_rejects_wrong_checksum():
    typo = "0xb" + MINING[3:]  # one capital letter lowered: still mixed case, checksum now wrong
    assert not is_unchecksummed(typo)
    with pytest.raises(PayoutError, match="checksum"):
        check_payout(typo, FORBIDDEN, NO_CODE)


def test_check_payout_rejects_contract_code_but_accepts_eip7702_wallet():
    with pytest.raises(PayoutError, match="smart contract"):
        check_payout(WALLET, FORBIDDEN, lambda a: bytes.fromhex("6080604052"))
    delegated = b"\xef\x01\x00" + bytes(20)
    assert is_delegated_eoa(delegated)
    assert check_payout(WALLET, FORBIDDEN, lambda a: delegated) == WALLET


def test_check_payout_rejects_gas_wallet():
    forbidden = dict(FORBIDDEN, **{WALLET.lower(): "gas wallet of this miner"})
    with pytest.raises(PayoutError, match="gas wallet"):
        check_payout(WALLET, forbidden, NO_CODE)


def test_check_payout_accepts_wallet_and_checksums():
    assert check_payout(WALLET.lower(), FORBIDDEN, NO_CODE) == WALLET
    assert check_payout("  " + WALLET + " ", FORBIDDEN, NO_CODE) == WALLET


def test_unchecksummed_detection():
    assert is_unchecksummed(WALLET.lower())
    assert is_unchecksummed("0x" + WALLET[2:].upper())
    assert not is_unchecksummed(MINING)  # mixed case: carries the EIP-55 checksum


def test_ask_payout_shows_warning_rejects_and_requires_confirmation(capsys):
    answers = _inputs(
        "0x" + "0" * 40,          # zero address: refused
        MINING,                   # protocol contract: refused
        WALLET.lower(),           # accepted syntax, no checksum ...
        Account.create().address, # ... confirmation differs: start again
        WALLET.lower(),
        WALLET,                   # confirmation matches (case-insensitive)
    )
    assert app.ask_payout(FORBIDDEN, NO_CODE, ask=answers) == WALLET
    out = capsys.readouterr().out
    assert PAYOUT_WARNING in out
    assert out.index(PAYOUT_WARNING) < out.index("zero address")
    assert "zero address" in out and "ProofMining contract" in out
    assert "no capital letters" in out and "differ" in out
    assert "does not need any BNB" not in out


def test_ask_payout_network_error_is_retried(capsys):
    calls = {"n": 0}

    def flaky(addr):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("down")
        return b""

    assert app.ask_payout(FORBIDDEN, flaky, ask=_inputs(WALLET, WALLET, WALLET)) == WALLET
    assert "Could not check the address" in capsys.readouterr().out


def test_payout_from_config_validation():
    assert app.payout_from_config(WALLET, FORBIDDEN, NO_CODE, interactive=False) == WALLET
    for bad in ("0x" + "0" * 40, LOTS, "0xnot-an-address"):
        with pytest.raises(PayoutError):
            app.payout_from_config(bad, FORBIDDEN, NO_CODE, interactive=False)
    with pytest.raises(PayoutError, match="smart contract"):
        app.payout_from_config(WALLET, FORBIDDEN, lambda a: b"\x60\x80", interactive=False)
    # lowercase in the config: needs confirmation, impossible without a console
    with pytest.raises(PayoutError, match="no checksum"):
        app.payout_from_config(WALLET.lower(), FORBIDDEN, NO_CODE, interactive=False)
    assert app.payout_from_config(WALLET.lower(), FORBIDDEN, NO_CODE, ask=_inputs(WALLET.lower()), interactive=True) == WALLET
    with pytest.raises(PayoutError, match="did not match"):
        app.payout_from_config(WALLET.lower(), FORBIDDEN, NO_CODE, ask=_inputs(Account.create().address), interactive=True)


def test_cli_beneficiary_check_refuses_protocol_addresses(monkeypatch):
    class FakeEth:
        def get_code(self, a):
            return b""

    class FakeChain:
        address = MINING
        account = None
        w3 = type("W3", (), {"eth": FakeEth()})()

    monkeypatch.setattr("proofminer.payout.protocol_addresses", lambda w3, c, g=None: dict(FORBIDDEN))
    assert cli.check_beneficiaries(FakeChain(), [WALLET.lower()]) == [WALLET]
    with pytest.raises(SystemExit, match="checksum"):
        cli.check_beneficiaries(FakeChain(), ["0xb" + MINING[3:]])
    with pytest.raises(SystemExit, match="MiningLots"):
        cli.check_beneficiaries(FakeChain(), [WALLET, LOTS])
    with pytest.raises(SystemExit, match="zero address"):
        cli.check_beneficiaries(FakeChain(), ["0x" + "0" * 40])


# -- M-8: gas key and config files ------------------------------------------------------------------
def test_gas_key_created_private_and_reused(tmp_path, monkeypatch):
    calls = []
    real_run = subprocess.run
    monkeypatch.setattr(safety.subprocess, "run", lambda args, **kw: calls.append((args, kw)) or real_run(args, **kw))
    path = tmp_path / app.KEY_FILE
    key = app.load_or_create_gas_key(path)
    Account.from_key(key)
    assert app.load_or_create_gas_key(path) == key
    if sys.platform == "win32":
        args, kw = calls[0]
        assert isinstance(args, list) and args[:2] == ["icacls", str(path)]
        assert args[2:4] == ["/inheritance:r", "/grant:r"] and args[4] == f"{os.environ['USERNAME']}:F"
        assert not kw.get("shell")
        acl = real_run(["icacls", str(path)], capture_output=True, text=True).stdout
        assert "Authenticated Users" not in acl and "BUILTIN\\Users" not in acl
        assert os.environ["USERNAME"].lower() in acl.lower()
    else:
        assert (path.stat().st_mode & 0o777) == 0o600


@pytest.mark.parametrize("text", [
    "PROOFMINT_SUBMITTER_KEY={k}\n",
    "﻿PROOFMINT_SUBMITTER_KEY={k}\r\n",
    "# comment\nexport PROOFMINT_SUBMITTER_KEY = {k}\n",
    "PROOFMINT_SUBMITTER_KEY = \"{k}\"\n",
    "  export   PROOFMINT_SUBMITTER_KEY='{k}'  \n",
])
def test_gas_key_tolerant_parsing(tmp_path, monkeypatch, text):
    key = "0x" + bytes(Account.create().key).hex()
    path = tmp_path / app.KEY_FILE
    path.write_bytes(text.format(k=key).encode("utf-8"))
    assert app.load_or_create_gas_key(path) == key
    assert path.read_bytes() == text.format(k=key).encode("utf-8")  # read, never rewritten
    monkeypatch.delenv("PROOFMINT_SUBMITTER_KEY", raising=False)
    assert keyenv.load_key("PROOFMINT_TEST_KEY_ABSENT", path) is None
    assert keyenv.load_key("PROOFMINT_SUBMITTER_KEY", path) == key


@pytest.mark.parametrize("content", ["garbage without a key\n", "PROOFMINT_SUBMITTER_KEY=\n",
                                     "PROOFMINT_SUBMITTER_KEY=0x1234\n", "OTHER_KEY=0xabc\n"])
def test_gas_key_unreadable_file_is_never_overwritten(tmp_path, content):
    path = tmp_path / app.KEY_FILE
    path.write_text(content)
    before = path.read_bytes()
    with pytest.raises(SystemExit) as exc:
        app.load_or_create_gas_key(path)
    assert "was not changed" in str(exc.value.code) and "move the file" in str(exc.value.code)
    assert path.read_bytes() == before


def test_write_private_exclusive_never_overwrites(tmp_path):
    p = tmp_path / "x.env"
    safety.write_private(p, "one", exclusive=True)
    with pytest.raises(FileExistsError):
        safety.write_private(p, "two", exclusive=True)
    assert p.read_text() == "one"


def test_config_saved_private_and_bad_config_not_overwritten(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(safety, "restrict_windows_acl", lambda p: calls.append(p) or True)
    p = tmp_path / app.CONFIG_FILE
    app.save_config(p, {"payout": WALLET})
    assert app.load_config(p) == {"payout": WALLET}
    if sys.platform == "win32":
        assert calls == [p]
    else:
        assert (p.stat().st_mode & 0o777) == 0o600
    p.write_text("{broken")
    with pytest.raises(SystemExit, match="cannot be read"):
        app.load_config(p)
    assert p.read_text() == "{broken"


def test_gitignore_covers_miner_files():
    lines = (ROOT / ".gitignore").read_text().splitlines()
    for name in ("proofminer-gas-wallet.env", "proofminer-config.json", "proofminer-log.jsonl"):
        assert name in lines


# -- M-2: the packaged window always stays open ------------------------------------------------------
@pytest.mark.parametrize("raise_, code, shown", [
    (SystemExit(0), 0, None),
    (None, 0, None),
    (SystemExit(2), 2, None),
    (SystemExit("Mining stopped: every GPU worker has stopped"), 1, "every GPU worker has stopped"),
    (RuntimeError("boom"), 1, "Error: boom"),
    (KeyboardInterrupt(), 0, "Stopped."),
])
def test_entry_pauses_on_every_exit_when_frozen(monkeypatch, capsys, raise_, code, shown):
    def fake_main():
        if raise_ is not None:
            raise raise_

    prompts = []
    monkeypatch.setattr(app, "main", fake_main)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(app, "owns_console", lambda: True)  # started by double-click: Windows opened the window
    monkeypatch.setattr("builtins.input", lambda p="": prompts.append(p) or "")
    with pytest.raises(SystemExit) as exc:
        app.entry()
    assert (exc.value.code or 0) == code
    assert prompts and "Press Enter to close" in prompts[0]
    if shown:
        assert shown in capsys.readouterr().out


def test_entry_does_not_pause_when_run_from_a_terminal(monkeypatch):
    monkeypatch.setattr(app, "main", lambda: None)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(app, "owns_console", lambda: False)  # e.g. `ProofMint-Miner.exe --help` in PowerShell
    monkeypatch.setattr("builtins.input", lambda p="": pytest.fail("must not pause in an existing terminal"))
    with pytest.raises(SystemExit):
        app.entry()


def test_entry_does_not_pause_from_source(monkeypatch):
    monkeypatch.setattr(app, "main", lambda: None)
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr("builtins.input", lambda p="": pytest.fail("must not pause from source"))
    with pytest.raises(SystemExit) as exc:
        app.entry()
    assert not exc.value.code


def test_title_is_ascii_and_notice_mentions_one_wallet_per_pc():
    assert app.TITLE.isascii()
    assert "One gas wallet per PC" in app.GAS_WALLET_PER_PC and app.KEY_FILE in app.GAS_WALLET_PER_PC
    src = (ROOT / "miner/proofminer/app.py").read_text(encoding="utf-8")
    assert "say(TITLE)" in src and "does not need any BNB" not in src


def test_packaged_command_names(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    assert cli.prog_name() == "ProofMint-Miner.exe"
    monkeypatch.delattr(sys, "frozen")
    assert cli.prog_name() == "python -m proofminer"


# -- M-12d: RPC URLs are never printed in full --------------------------------------------------------
@pytest.mark.parametrize("url, shown", [
    ("https://bsc-mainnet.nodereal.io/v1/0123456789abcdef", "https://bsc-mainnet.nodereal.io/…"),
    ("https://rpc.example.com/?apikey=SECRET", "https://rpc.example.com/…"),
    ("https://user:pass@rpc.example.com:8545/x", "https://rpc.example.com:8545/…"),
    ("https://bsc-dataseed.bnbchain.org", "https://bsc-dataseed.bnbchain.org"),
    ("https://bsc-dataseed.bnbchain.org/", "https://bsc-dataseed.bnbchain.org"),
])
def test_mask_url(url, shown):
    assert safety.mask_url(url) == shown


def test_scrub_removes_registered_url_and_path(capsys, tmp_path):
    url = "https://bsc.example-provider.io/v3/SECRETKEY123?token=ALSOSECRET"
    safety.register_url(url)
    msg = (f"HTTPSConnectionPool(host='bsc.example-provider.io', port=443): Max retries exceeded with url: "
           f"/v3/SECRETKEY123?token=ALSOSECRET; also {url}")
    out = safety.scrub(msg)
    assert "SECRETKEY123" not in out and "ALSOSECRET" not in out
    cli.log(f"job refresh failed ({msg})")
    assert "SECRETKEY123" not in capsys.readouterr().out
    plog = cli.ProofLog(str(tmp_path / "log.jsonl"))
    plog.write(kind="submit-error", error=msg)
    assert "SECRETKEY123" not in (tmp_path / "log.jsonl").read_text()


def test_chain_connection_error_masks_url():
    from proofminer.chain import Chain

    with pytest.raises(ConnectionError) as exc:
        Chain("http://127.0.0.1:1/v3/TOPSECRETKEY", MINING)
    assert "TOPSECRETKEY" not in str(exc.value) and "127.0.0.1" in str(exc.value)


# -- M-4, M-9: packaged README and build data; M-12h: requirements ----------------------------------------
def test_packaged_readme_and_build_data():
    import build_miner

    text = build_miner.README.format(version="1.2.3", exe="ProofMint-Miner.exe", site="https://example.org")
    assert ("Tested: NVIDIA GeForce GTX 1660 SUPER (6 GB) on Windows 11 with the OpenCL backend. Expected to work, "
            "untested: other NVIDIA, AMD and Intel GPUs with OpenCL 1.2 and at least 4 GB of VRAM; the miner checks "
            "GPU results against a CPU reference every epoch and stops if they don't match. Memory pre-check and "
            "temperature protection work on NVIDIA only. Not code-signed.") in text
    assert PAYOUT_WARNING in text
    assert "One gas wallet per PC" in text and "delete proofminer-gas-wallet.env" in text
    assert "2 GiB" in text and "32 bytes per element" in text
    assert "OKX" not in text and "Rewards go there" not in text
    data = build_miner.pyinstaller_data(";")
    assert len(data) == 8 and all(flag == "--add-data" for flag in data[::2])
    vec = [d for d in data[1::2] if "autolykos2.json" in d]
    assert vec and vec[0].endswith(";vectors") and Path(vec[0].split(";")[0]).is_file()


def test_vectors_path_frozen_and_source(monkeypatch, tmp_path):
    from proofminer import selftest

    assert selftest.vectors_path() == ROOT / "vectors" / "autolykos2.json" and selftest.vectors_path().is_file()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert selftest.vectors_path() == tmp_path / "vectors" / "autolykos2.json"
    with pytest.raises(FileNotFoundError, match="test vectors not found"):
        selftest.check_shared_vectors(device=None)


def test_requirements_split():
    def names(p):
        return [ln.split("#")[0].strip() for ln in (ROOT / p).read_text().splitlines() if ln.split("#")[0].strip()]

    miner = names("miner/requirements.txt")
    assert not any(r.startswith(("anthropic", "pytest")) for r in miner)
    assert any(r.startswith("pyopencl") for r in miner) and any(r.startswith("web3") for r in miner)
    dev = names("requirements-dev.txt")
    assert "-r miner/requirements.txt" in dev and "-r indexer/requirements.txt" in dev
    assert any(r.startswith("pytest") for r in dev)
    assert any(r.startswith("anthropic") for r in names("indexer/requirements.txt"))  # assistant keeps its dependency
