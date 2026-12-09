"""ProofMint job format and solution check, independent of the miner and the contracts."""
from __future__ import annotations

from eth_abi import encode
from eth_utils import keccak, to_checksum_address

from . import autolykos2

JOB_TAG = keccak(b"ProofMint.v2.job")
JOB_TAG_V1 = keccak(b"ProofMint.v1.job")  # retired deployments (their headers did not commit to the difficulty)
MAX_UINT256 = (1 << 256) - 1


def job_header(chain_id: int, contract: str, epoch: int, challenge: bytes, beneficiary: str, tip_bps: int,
               difficulty: int | None) -> bytes:
    """keccak256(abi.encode(JOB_TAG, chainid, contract, epoch, challenge, beneficiary, tipBps, difficulty)).

    The difficulty is part of the job: a solution is valid for exactly the difficulty chosen before hashing.
    `difficulty=None` gives the legacy v1 format of the retired deployments (no difficulty, v1 tag)."""
    base = [chain_id, to_checksum_address(contract), epoch, challenge, to_checksum_address(beneficiary), tip_bps]
    types = ["bytes32", "uint256", "address", "uint256", "bytes32", "address", "uint16"]
    if difficulty is None:
        return keccak(encode(types, [JOB_TAG_V1, *base]))
    return keccak(encode(types + ["uint256"], [JOB_TAG, *base, difficulty]))


def target(difficulty: int) -> int:
    """A solution is valid iff hit < MAX_UINT256 // difficulty (mirrors ProofMining.submit)."""
    return MAX_UINT256 // difficulty


def check(header: bytes, nonce: int, epoch: int, table_size: int, difficulty: int) -> tuple[bool, int]:
    h = autolykos2.hit(header, nonce.to_bytes(8, "big"), epoch, table_size)
    return h < target(difficulty), h


def rig_registration_message(chain_id: int, contract: str, payout: str, gas: str, ts: int) -> str:
    """Text a miner's gas wallet signs (personal_sign) to link itself to a payout address on the website.
    It moves nothing and costs nothing; it only lets the site list the gas wallet before its first proof."""
    return (f"ProofMint gas wallet\nchain: {chain_id}\ncontract: {to_checksum_address(contract)}\n"
            f"payout: {to_checksum_address(payout)}\ngas wallet: {to_checksum_address(gas)}\ntime: {int(ts)}")

