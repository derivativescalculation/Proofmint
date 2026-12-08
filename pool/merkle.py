"""Merkle trees compatible with OpenZeppelin MerkleProof (sorted pairs) and PoolPayout's leaf encoding:
leaf = keccak256(bytes.concat(keccak256(abi.encode(account, amount))))."""
from __future__ import annotations

from eth_abi import encode
from eth_utils import keccak, to_checksum_address


def leaf(account: str, amount: int) -> bytes:
    return keccak(keccak(encode(["address", "uint256"], [to_checksum_address(account), amount])))


def _pair(a: bytes, b: bytes) -> bytes:
    return keccak(a + b) if a < b else keccak(b + a)


def build(payouts: dict[str, int]) -> tuple[bytes, dict[str, list[bytes]]]:
    """Returns (root, proofs per account). Accounts with a zero amount are left out."""
    items = sorted((to_checksum_address(a), v) for a, v in payouts.items() if v > 0)
    if not items:
        return bytes(32), {}
    leaves = [leaf(a, v) for a, v in items]
    layers = [leaves]
    while len(layers[-1]) > 1:
        cur, nxt = layers[-1], []
        for i in range(0, len(cur), 2):
            nxt.append(_pair(cur[i], cur[i + 1]) if i + 1 < len(cur) else cur[i])
        layers.append(nxt)
    proofs = {}
    for idx, (acct, _) in enumerate(items):
        proof, i = [], idx
        for layer in layers[:-1]:
            sib = i ^ 1
            if sib < len(layer):
                proof.append(layer[sib])
            i //= 2
        proofs[acct] = proof
    return layers[-1][0], proofs


def verify(root: bytes, account: str, amount: int, proof: list[bytes]) -> bool:
    h = leaf(account, amount)
    for p in proof:
        h = _pair(h, p)
    return h == root
