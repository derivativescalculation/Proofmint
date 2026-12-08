"""ProofMint job format and solution check, independent of the miner and the contracts."""
from __future__ import annotations

from eth_abi import encode
from eth_utils import keccak, to_checksum_address

from . import autolykos2

JOB_TAG = keccak(b"ProofMint.v1.job")
MAX_UINT256 = (1 << 256) - 1


def job_header(chain_id: int, contract: str, epoch: int, challenge: bytes, beneficiary: str, tip_bps: int) -> bytes:
    """keccak256(abi.encode(JOB_TAG, chainid, contract, epoch, challenge, beneficiary, tipBps))."""
    return keccak(
        encode(
            ["bytes32", "uint256", "address", "uint256", "bytes32", "address", "uint16"],
            [JOB_TAG, chain_id, to_checksum_address(contract), epoch, challenge, to_checksum_address(beneficiary), tip_bps],
        )
    )


def target(difficulty: int) -> int:
    """A solution is valid iff hit < MAX_UINT256 // difficulty (mirrors ProofMining.submit)."""
    return MAX_UINT256 // difficulty


def check(header: bytes, nonce: int, epoch: int, table_size: int, difficulty: int) -> tuple[bool, int]:
    h = autolykos2.hit(header, nonce.to_bytes(8, "big"), epoch, table_size)
    return h < target(difficulty), h
