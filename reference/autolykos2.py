"""Reference implementation of the Autolykos v2 hit function (Ergo), bit-exact.

This is the slow, readable implementation used as the source of truth for the
GPU kernel and the Solidity verifier. It follows
ergoplatform/ergo AutolykosPowScheme.hitForVersion2ForMessage.
"""
from __future__ import annotations

import hashlib
import struct

K = 32  # number of table elements summed per nonce
M = b"".join(struct.pack(">Q", i) for i in range(1024))  # 8192-byte constant


def blake2b256(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=32).digest()


def element(j: int, h: int) -> int:
    """Table element r_j = last 31 bytes of H(j || h || M), as an unsigned integer."""
    return int.from_bytes(blake2b256(struct.pack(">II", j, h) + M)[1:], "big")


def gen_indexes(seed: bytes, n: int) -> list[int]:
    digest = blake2b256(seed)
    ext = digest + digest[:3]
    return [int.from_bytes(ext[t:t + 4], "big") % n for t in range(K)]


def hit(msg: bytes, nonce: bytes, h: int, n: int) -> int:
    """Autolykos v2 hit for a 32-byte message, 8-byte nonce, height/epoch h and table size n."""
    assert len(msg) == 32 and len(nonce) == 8
    i = int.from_bytes(blake2b256(msg + nonce)[-8:], "big") % n
    f = element(i, h).to_bytes(31, "big")
    seed = f + msg + nonce
    total = sum(element(j, h) for j in gen_indexes(seed, n))
    return int.from_bytes(blake2b256(total.to_bytes(32, "big")), "big")


def calc_n_ergo(height: int, n_base_log2: int = 26) -> int:
    """Ergo mainnet table-size schedule (used only to reproduce Ergo test vectors)."""
    n = 1 << n_base_log2
    height = min(4198400, height)
    if height < 600 * 1024:
        return n
    for _ in range((height - 600 * 1024) // (50 * 1024) + 1):
        n = n // 100 * 105
    return n
