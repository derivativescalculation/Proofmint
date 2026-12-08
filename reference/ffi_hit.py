"""FFI helper for Foundry's differential fuzz test: prints the ABI-encoded Autolykos v2 hit.

    python ../reference/ffi_hit.py <msg-hex> <nonce> <height> <n>
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reference.autolykos2 import hit  # noqa: E402

msg, nonce, height, n = sys.argv[1:5]
h = hit(bytes.fromhex(msg.removeprefix("0x")), int(nonce, 0).to_bytes(8, "big"), int(height, 0), int(n, 0))
sys.stdout.write("0x" + h.to_bytes(32, "big").hex())
