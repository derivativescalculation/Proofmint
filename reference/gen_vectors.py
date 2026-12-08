"""Generates vectors/autolykos2.json: Autolykos v2 test vectors shared by every implementation.

    python -m reference.gen_vectors

Consumers: reference/test_autolykos2.py (Python), contracts/test/Autolykos2Vectors.t.sol
(Solidity + EIP-152 precompile), tools/js-verifier (from-scratch JavaScript BLAKE2b), and
`proofminer selftest --vectors` (OpenCL GPU kernel). The Ergo vector comes from Ergo's own
test suite. Every other expected value was computed by this reference, and the other three
implementations must reproduce it independently.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .autolykos2 import hit

OUT = Path(__file__).resolve().parents[1] / "vectors" / "autolykos2.json"


def _msg(tag: str) -> bytes:
    return hashlib.sha256(tag.encode()).digest()


# (label, msg, nonce, height, N). The table sizes stay small enough for a GPU to rebuild each one quickly.
CASES = [
    ("ergo-mainnet-614400", bytes.fromhex("548c3e602a8f36f8f2738f5f643b02425038044d98543a51cabaa9785e7e864f"),
     0x3105, 614400, 70464240),
    ("min-table-2^16", _msg("a"), 0, 0, 1 << 16),
    ("prime-table", _msg("b"), 1, 1, 1000003),
    ("height-0-nonce-max", _msg("c"), (1 << 64) - 1, 0, 1 << 20),
    ("height-int31-max", _msg("d"), 0x0123456789ABCDEF, (1 << 31) - 1, 1 << 20),
    ("msg-all-zero", bytes(32), 42, 7, (1 << 20) + 7),
    ("msg-all-ff", b"\xff" * 32, 43, 7, (1 << 20) + 7),
    ("devnet-table-a", _msg("e"), 123456789, 3, 1 << 26),
    ("devnet-table-b", _msg("f"), 987654321, 3, 1 << 26),
    ("high-nonce-bit", _msg("g"), 1 << 63, 99, 1 << 24),
]


def build() -> list[dict]:
    out = []
    for label, msg, nonce, height, n in CASES:
        h = hit(msg, nonce.to_bytes(8, "big"), height, n)
        out.append({"label": label, "msg": "0x" + msg.hex(), "nonce": str(nonce), "height": height, "n": n,
                    "hit": "0x" + h.to_bytes(32, "big").hex()})
    return out


def main() -> None:
    vectors = build()
    assert vectors[0]["hit"] == "0x0002fcb113fe65e5754959872dfdbffea0489bf830beb4961ddc0e9e66a1412a"
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({"algorithm": "autolykos-v2", "k": 32, "vectors": vectors}, indent=2) + "\n")
    print(f"wrote {len(vectors)} vectors to {OUT}")


if __name__ == "__main__":
    main()
