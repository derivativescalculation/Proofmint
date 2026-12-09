"""GPU-vs-reference self-tests. Mining refuses to start unless these pass."""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

from reference import autolykos2 as ref

from . import backends


class SelfTestError(AssertionError):
    """The GPU disagrees with the CPU reference. Mining must stop: retrying cannot fix a wrong result."""


def vectors_path() -> Path:
    """vectors/autolykos2.json: bundled with the program in the packaged build (PyInstaller puts data files
    under sys._MEIPASS), at the repository root when running from source."""
    if getattr(sys, "frozen", False) and getattr(sys, "_MEIPASS", None):
        return Path(sys._MEIPASS) / "vectors" / "autolykos2.json"
    return Path(__file__).resolve().parents[2] / "vectors" / "autolykos2.json"


VECTORS = vectors_path()


def _require(ok: bool, msg: str) -> None:
    if not ok:  # explicit check: `assert` would vanish under python -O
        raise SelfTestError(msg)

ERGO_MSG = bytes.fromhex("548c3e602a8f36f8f2738f5f643b02425038044d98543a51cabaa9785e7e864f")
ERGO_NONCE = 0x3105
ERGO_HEIGHT = 614400
ERGO_N = 70464240
ERGO_HIT = 0x0002FCB113FE65E5754959872DFDBFFEA0489BF830BEB4961DDC0E9E66A1412A


def check_engine(engine, height: int, samples: int = 64, log=print) -> None:
    """Compares GPU table elements and hits with the Python reference. Raises SelfTestError on mismatch."""
    rng = random.Random(height)
    idx = [0, engine.table_size - 1] + [rng.randrange(engine.table_size) for _ in range(samples)]
    for j, got in zip(idx, engine.read_elements(idx)):
        _require(got == ref.element(j, height), f"table element {j} mismatch")
    header = rng.randbytes(32)
    base = rng.getrandbits(63)
    gpu = engine.hits(header, base, samples)
    for k, got in enumerate(gpu):
        want = ref.hit(header, (base + k).to_bytes(8, "big"), height, engine.table_size)
        _require(got == want, f"hit mismatch at nonce {base + k}")
    log(f"  self-test: {len(idx)} table elements and {samples} hits match the reference")


def check_shared_vectors(device, path: Path | None = None, log=print) -> int:
    """Rebuilds the table for every shared vector (grouped by N and height) and checks the GPU hit."""
    path = path or vectors_path()
    if not path.is_file():
        raise FileNotFoundError(f"test vectors not found at {path}")
    vectors = json.loads(path.read_text())["vectors"]
    groups: dict[tuple[int, int], list[dict]] = {}
    for v in vectors:
        groups.setdefault((v["n"], v["height"]), []).append(v)
    checked = 0
    for (n, height), vs in groups.items():
        with backends.open_engine(device, n) as engine:
            engine.build_table(height, log=log)
            for v in vs:
                got = engine.hits(bytes.fromhex(v["msg"][2:]), int(v["nonce"]), 1)[0]
                _require(got == int(v["hit"], 16), f"vector {v['label']} mismatch: {got:064x}")
                log(f"  OK   {v['label']:<22} N={n:,} h={height}")
                checked += 1
    return checked


def check_ergo_vector(device, log=print) -> None:
    """Rebuilds a 2.1 GiB table for Ergo's official vector and checks the GPU hit."""
    log(f"  building Ergo test table (N={ERGO_N:,}, h={ERGO_HEIGHT}) ...")
    with backends.open_engine(device, ERGO_N) as engine:
        secs = engine.build_table(ERGO_HEIGHT)
        got = engine.hits(ERGO_MSG, ERGO_NONCE, 1)[0]
    _require(got == ERGO_HIT, f"Ergo vector mismatch: {got:064x}")
    log(f"  Ergo official vector: OK (table built in {secs:.1f}s)")
