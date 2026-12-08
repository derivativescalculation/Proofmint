"""Bit-for-bit cross-implementation check of Autolykos v2 on random inputs.

    .venv-cuda/Scripts/python.exe tools/crosscheck.py [--gpu-nonces 1000000] [--ref-nonces 2000] [--cases 24]

Implementations: CUDA kernel, OpenCL kernel, Python reference (hashlib BLAKE2), independent JavaScript
(BLAKE2b from RFC 7693) and the Solidity verifier (EIP-152 precompile) executed by a local anvil node.

1. Bulk GPU agreement on one 2^26 table: CUDA vs OpenCL on --gpu-nonces consecutive nonces and 100,000
   random table elements; the Python reference on a random subset (--ref-nonces).
2. Five-way agreement on --cases random (msg, nonce, height, N) cases with small tables.
Exit code 0 only if every implementation agrees on every input.
"""
from __future__ import annotations

import argparse
import json
import random
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "miner"))

from proofminer import backends  # noqa: E402
from reference import autolykos2 as ref  # noqa: E402

failures = 0


def report(name: str, ok: bool, detail: str) -> None:
    global failures
    failures += not ok
    print(f"  [{'ok' if ok else 'FAIL'}] {name}: {detail}")


def gpu_hits(backend: str, n: int, height: int, header: bytes, base: int, count: int, elems: list[int]):
    dev = backends.list_devices(backend)[0]
    with backends.open_engine(dev, n) as eng:
        eng.build_table(height)
        hits = []
        step = 1 << 18
        for off in range(0, count, step):
            hits += eng.hits(header, base + off, min(step, count - off))
        table = eng.read_elements(elems) if elems else []
    return hits, table


def solidity_hits(cases: list[tuple]) -> list[int]:
    from eth_abi import encode
    from eth_utils import keccak
    from web3 import Web3

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(["anvil", "--port", str(port), "--silent"])
    try:
        w3 = Web3(Web3.HTTPProvider(f"http://127.0.0.1:{port}"))
        for _ in range(100):
            if w3.is_connected():
                break
            time.sleep(0.1)
        code = json.loads((ROOT / "contracts/out/Autolykos2.t.sol/Autolykos2Harness.json").read_text())["deployedBytecode"]["object"]
        at = "0x00000000000000000000000000000000000a1701"
        sel = keccak(b"hit(bytes32,uint64,uint32,uint32)")[:4]
        out = []
        for msg, nonce, h, n in cases:
            data = sel + encode(["bytes32", "uint64", "uint32", "uint32"], [msg, nonce, h, n])
            r = w3.provider.make_request("eth_call", [{"to": at, "data": "0x" + data.hex(), "gas": hex(30_000_000)}, "latest", {at: {"code": code}}])
            out.append(int(r["result"], 16))
        return out
    finally:
        proc.terminate()


def js_hits(cases: list[tuple]) -> list[int]:
    stdin = "\n".join(json.dumps({"msg": "0x" + m.hex(), "nonce": str(nn), "height": h, "n": n}) for m, nn, h, n in cases) + "\n"
    res = subprocess.run(["node", str(ROOT / "tools/js-verifier/hit-batch.mjs")], input=stdin, capture_output=True, text=True, check=True)
    return [int(x, 16) for x in res.stdout.split()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gpu-nonces", type=int, default=1_000_000)
    ap.add_argument("--ref-nonces", type=int, default=2_000)
    ap.add_argument("--cases", type=int, default=24)
    ap.add_argument("--search-nonces", type=int, default=1 << 24)
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()
    seed = args.seed if args.seed is not None else secrets.randbits(32)
    rng = random.Random(seed)
    print(f"seed {seed}")

    # 1. bulk GPU agreement on the production table size
    n, height = 1 << 26, rng.randrange(1 << 31)
    header, base = rng.randbytes(32), rng.getrandbits(63)
    elems = [rng.randrange(n) for _ in range(100_000)] + [0, n - 1]
    print(f"1. bulk: N=2^26, height {height}, {args.gpu_nonces:,} nonces from {base:#x}")
    t = time.time(); cuda_h, cuda_t = gpu_hits("cuda", n, height, header, base, args.gpu_nonces, elems); tc = time.time() - t
    t = time.time(); ocl_h, ocl_t = gpu_hits("opencl", n, height, header, base, args.gpu_nonces, elems); to = time.time() - t
    report("CUDA vs OpenCL hits", cuda_h == ocl_h, f"{sum(a == b for a, b in zip(cuda_h, ocl_h)):,}/{len(cuda_h):,} identical")
    report("CUDA vs OpenCL table elements", cuda_t == ocl_t, f"{sum(a == b for a, b in zip(cuda_t, ocl_t)):,}/{len(cuda_t):,} identical")
    sub = rng.sample(range(args.gpu_nonces), args.ref_nonces)
    ref_ok = sum(ref.hit(header, (base + i).to_bytes(8, "big"), height, n) == cuda_h[i] for i in sub)
    report("CUDA vs Python reference hits", ref_ok == len(sub), f"{ref_ok:,}/{len(sub):,} identical (random subset)")
    el_sub = rng.sample(range(len(elems)), min(1000, len(elems)))
    el_ok = sum(ref.element(elems[i], height) == cuda_t[i] for i in el_sub)
    report("CUDA vs Python reference table elements", el_ok == len(el_sub), f"{el_ok:,}/{len(el_sub):,} identical")

    # 1b. the mining kernel itself: search() must find exactly the same nonces on both backends,
    #     and every found nonce must verify against the Python reference
    span, target = args.search_nonces, ((1 << 256) - 1) // 4096
    found = {}
    for b in ("cuda", "opencl"):
        dev = backends.list_devices(b)[0]
        with backends.open_engine(dev, n) as eng:
            eng.build_table(height)
            hits_, overflow = [], 0
            step = 1 << 18  # ~64 expected solutions per launch, far below max_out (1024)
            for off in range(0, span, step):
                r = eng.search(header, target, base + off, min(step, span - off))
                hits_ += r.nonces
                overflow += r.overflow
            found[b] = sorted(hits_)
            report(f"search(): {b} result buffer never overflowed", overflow == 0, f"{overflow} dropped")
    report("search(): CUDA vs OpenCL found nonces", found["cuda"] == found["opencl"],
           f"{len(found['cuda']):,} vs {len(found['opencl']):,} solutions over {span:,} nonces (expected ~{span // 4096:,})")
    sample = found["cuda"][:: max(1, len(found["cuda"]) // 300)]
    ok = sum(ref.hit(header, x.to_bytes(8, "big"), height, n) < target for x in sample)
    report("search(): found nonces verify in Python", ok == len(sample), f"{ok}/{len(sample)} sampled solutions valid")

    # 2. five-way agreement on random small-table cases
    sizes = [1 << 16, (1 << 20) + 7, 1000003, 1 << 22]
    cases = [(rng.randbytes(32), rng.getrandbits(64), rng.randrange(1 << 31), rng.choice(sizes)) for _ in range(args.cases)]
    print(f"2. five-way: {len(cases)} random cases (N in {sizes})")
    py = [ref.hit(m, nn.to_bytes(8, "big"), h, nsz) for m, nn, h, nsz in cases]
    results = {"Python": py}
    for b in ("cuda", "opencl"):
        out = []
        for m, nn, h, nsz in cases:
            out.append(gpu_hits(b, nsz, h, m, nn, 1, [])[0][0])
        results[b.upper() if b == "cuda" else "OpenCL"] = out
    results["JavaScript"] = js_hits(cases)
    results["Solidity (anvil)"] = solidity_hits(cases) if shutil.which("anvil") else None
    for name, vals in results.items():
        if name == "Python":
            continue
        if vals is None:
            report(f"{name} vs Python", False, "anvil not found")
            continue
        same = sum(a == b for a, b in zip(vals, py))
        report(f"{name} vs Python", same == len(py), f"{same}/{len(py)} identical")
    print("RESULT:", "ALL IMPLEMENTATIONS AGREE" if failures == 0 else f"{failures} DISAGREEMENTS")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
