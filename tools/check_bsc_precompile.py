"""Checks that the BLAKE2b compression precompile (EIP-152, address 0x09) on live BSC endpoints returns
the same BLAKE2b-512("abc") digest as Python's hashlib, and prints chain head facts.

    python tools/check_bsc_precompile.py [rpc ...]
"""
from __future__ import annotations

import hashlib
import json
import struct
import sys
import urllib.request

IV = [0x6a09e667f3bcc908, 0xbb67ae8584caa73b, 0x3c6ef372fe94f82b, 0xa54ff53a5f1d36f1,
      0x510e527fade682d1, 0x9b05688c2b3e6c1f, 0x1f83d9abfb41bd6b, 0x5be0cd19137e2179]
DEFAULT = ["https://bsc-dataseed.bnbchain.org", "https://data-seed-prebsc-1-s1.bnbchain.org:8545"]


def rpc(url: str, method: str, params: list):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(url, body, {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=20))["result"]


def main() -> int:
    h = IV[:]
    h[0] ^= 0x01010040
    data = struct.pack(">I", 12) + b"".join(struct.pack("<Q", x) for x in h) + b"abc".ljust(128, b"\0") \
        + struct.pack("<QQ", 3, 0) + b"\x01"
    expected = hashlib.blake2b(b"abc").hexdigest()
    ok = True
    for url in sys.argv[1:] or DEFAULT:
        out = rpc(url, "eth_call", [{"to": "0x" + "0" * 39 + "9", "data": "0x" + data.hex()}, "latest"])[2:]
        chain = int(rpc(url, "eth_chainId", []), 16)
        blk = rpc(url, "eth_getBlockByNumber", ["latest", False])
        fin = rpc(url, "eth_getBlockByNumber", ["finalized", False])
        match = out == expected
        ok &= match
        print(f"chain {chain}: precompile {'MATCH' if match else 'MISMATCH'} | head {int(blk['number'], 16)} "
              f"finalized {int(fin['number'], 16)} | gasLimit {int(blk['gasLimit'], 16):,} | "
              f"gasPrice {int(rpc(url, 'eth_gasPrice', []), 16) / 1e9} gwei")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
