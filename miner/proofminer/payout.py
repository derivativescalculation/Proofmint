"""Payout address checks.

Rewards are credited to the payout address inside the ProofMint contracts (MiningLots). Moving them into the
wallet needs a transaction signed by that address. An address nobody can sign for (an exchange deposit
address, a contract, a typo, the zero address) loses its rewards permanently, so such addresses are refused.
"""
from __future__ import annotations

import json
from pathlib import Path

from web3 import Web3

ABI_DIR = Path(__file__).with_name("abi")
ZERO = "0x" + "0" * 40

PAYOUT_WARNING = (
    "Use a wallet you control and can sign with on BNB Chain (MetaMask, Trust Wallet…). NOT an exchange deposit "
    "address. Your rewards are credited to this address on the ProofMint contracts; moving them into the wallet "
    "(Withdraw on the Portfolio page) needs a signature from this address and a little BNB for gas.")


class PayoutError(ValueError):
    """The address must not be used as a payout address. The message is shown to the user."""


def _hex_part(text: str) -> str:
    t = text.strip()
    return t[2:] if t[:2] in ("0x", "0X") else t


def is_unchecksummed(text: str) -> bool:
    """True for an all-lowercase or all-uppercase address: it carries no checksum, so a typo goes unnoticed."""
    h = _hex_part(text)
    letters = [c for c in h if c.isalpha()]
    return bool(letters) and (all(c.islower() for c in letters) or all(c.isupper() for c in letters))


def is_delegated_eoa(code: bytes) -> bool:
    """EIP-7702 delegation designator (0xef0100 + address): an ordinary key-controlled wallet that has turned on
    smart-account features (for example MetaMask's). Its owner signs as usual, so it can withdraw."""
    return len(code) == 23 and code[:3] == b"\xef\x01\x00"


def check_payout(text: str, forbidden: dict[str, str] | None = None, get_code=None) -> str:
    """Returns the checksummed address, or raises PayoutError with a plain-language reason.

    `forbidden` maps lowercase addresses to a name (protocol contracts, the gas wallet). `get_code(address)`
    returns the deployed bytecode; any contract code is refused. Errors from `get_code` propagate."""
    a = text.strip()
    if not a:
        raise PayoutError("No address entered.")
    h = _hex_part(a)
    if len(h) != 40 or any(c not in "0123456789abcdefABCDEF" for c in h):
        raise PayoutError("That is not a valid address. It starts with 0x and has 42 characters.")
    a = "0x" + h
    letters = [c for c in h if c.isalpha()]
    mixed = any(c.islower() for c in letters) and any(c.isupper() for c in letters)
    if not Web3.is_address(a) or (mixed and not Web3.is_checksum_address(a)):  # mixed case = EIP-55 checksum
        raise PayoutError("The capital letters in this address do not match its checksum, so it was probably "
                          "mistyped. Copy the address from your wallet app instead of typing it.")
    addr = Web3.to_checksum_address(a)
    if addr.lower() == ZERO:
        raise PayoutError("That is the zero address: nobody can withdraw from it.")
    name = (forbidden or {}).get(addr.lower())
    if name:
        raise PayoutError(f"That is the {name}, not your wallet. Enter the address of a wallet you control.")
    if get_code is not None:
        code = bytes(get_code(addr) or b"")
        if code and not is_delegated_eoa(code):
            raise PayoutError("That address is a smart contract, not a wallet you can sign with. Rewards credited "
                              "to it could never be withdrawn. Enter the address of a wallet you control.")
    return addr


def protocol_addresses(w3, contract: str, gas_wallet: str | None = None) -> dict[str, str]:
    """Addresses that must never be the payout address: ProofMining, its token and MiningLots (read from the
    chain), and the gas wallet of this PC. Lowercase address -> name."""
    mining_abi = json.loads((ABI_DIR / "ProofMining.json").read_text())
    mining = w3.eth.contract(Web3.to_checksum_address(contract), abi=mining_abi)
    out = {mining.address.lower(): "ProofMining contract"}
    out[mining.functions.token().call().lower()] = "PROOF token contract"
    if any(x.get("name") == "lots" for x in mining_abi):
        lots = mining.functions.lots().call()
        if int(lots, 16):
            out[lots.lower()] = "MiningLots contract"
    if gas_wallet:
        out[gas_wallet.lower()] = "gas wallet of this miner (it only pays fees; rewards must go to your own wallet)"
    return out
