"""Sustained OpenCL vs CUDA benchmark under identical conditions (local only; no chain).

    .venv-cuda/Scripts/python.exe tools/bench_backends.py [--rounds 2] [--seconds 120] [--warmup 20] [--cooldown 45]

Methodology (recorded in the output):
  - same GPU, table size 2^26, table height, 32-byte header and nonce schedule for every trial;
  - target = 0, so no solution is ever found and every trial does identical work;
  - backends are interleaved (opencl, cuda, opencl, cuda, ...) with a cooldown between trials to
    limit thermal and clock bias;
  - each trial: table build (timed), autotune, warm-up, then a timed window. Hashrate = hashes
    completed in the window / window wall time, so it includes launch and host overhead;
  - NVML is sampled once per second: board power, temperature, SM and memory clocks, utilisation,
    and VRAM used.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "miner"))

import pynvml  # noqa: E402

from proofminer import backends, cuda_engine  # noqa: E402

HEADER = bytes.fromhex("6a1b" * 16)
HEIGHT = 12345
N = 1 << 26


class Sampler(threading.Thread):
    def __init__(self, handle):
        super().__init__(daemon=True)
        self.h, self.samples, self.stop = handle, [], threading.Event()

    def run(self):
        while not self.stop.is_set():
            h = self.h
            try:
                self.samples.append({
                    "power_w": pynvml.nvmlDeviceGetPowerUsage(h) / 1000,
                    "temp_c": pynvml.nvmlDeviceGetTemperature(h, pynvml.NVML_TEMPERATURE_GPU),
                    "sm_mhz": pynvml.nvmlDeviceGetClockInfo(h, pynvml.NVML_CLOCK_SM),
                    "mem_mhz": pynvml.nvmlDeviceGetClockInfo(h, pynvml.NVML_CLOCK_MEM),
                    "util": pynvml.nvmlDeviceGetUtilizationRates(h).gpu,
                    "vram_mib": pynvml.nvmlDeviceGetMemoryInfo(h).used // 2**20,
                })
            except pynvml.NVMLError:
                pass
            self.stop.wait(1.0)


def trial(backend: str, seconds: float, warmup: float, handle) -> dict:
    dev = backends.list_devices(backend)[0]
    vram_before = pynvml.nvmlDeviceGetMemoryInfo(handle).used
    temp_start = pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU)
    eng = backends.open_engine(dev, N)
    try:
        build = eng.build_table(HEIGHT)
        vram_table = pynvml.nvmlDeviceGetMemoryInfo(handle).used - vram_before
        eng.autotune(HEADER)
        nonce = 1 << 40
        t_end = time.perf_counter() + warmup
        while time.perf_counter() < t_end:
            nonce += eng.search(HEADER, 0, nonce).hashes
        sampler = Sampler(handle)
        sampler.start()
        hashes, launches = 0, 0
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < seconds:
            r = eng.search(HEADER, 0, nonce)
            assert not r.nonces, "target 0 must never be met"
            nonce += r.hashes
            hashes += r.hashes
            launches += 1
        elapsed = time.perf_counter() - t0
        sampler.stop.set()
        sampler.join()
    finally:
        eng.destroy()
    s = sampler.samples
    agg = lambda k, f: round(f([x[k] for x in s]), 1) if s else None
    rate = hashes / elapsed
    power = agg("power_w", statistics.mean)
    return {
        "backend": backend, "engine": type(eng).__name__, "hashrate_mhs": round(rate / 1e6, 3),
        "hashes": hashes, "seconds": round(elapsed, 2), "launches": launches, "batch": eng.batch,
        "table_build_s": round(build, 3), "vram_table_mib": vram_table // 2**20,
        "power_avg_w": power, "power_max_w": agg("power_w", max), "khash_per_joule": round(rate / power / 1e3, 1) if power else None,
        "temp_start_c": temp_start, "temp_avg_c": agg("temp_c", statistics.mean), "temp_max_c": agg("temp_c", max),
        "sm_mhz_avg": agg("sm_mhz", statistics.mean), "mem_mhz_avg": agg("mem_mhz", statistics.mean),
        "util_avg": agg("util", statistics.mean), "vram_used_max_mib": agg("vram_mib", max), "samples": len(s),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--seconds", type=float, default=120)
    ap.add_argument("--warmup", type=float, default=20)
    ap.add_argument("--cooldown", type=float, default=45)
    ap.add_argument("--backends", default="opencl,cuda")
    ap.add_argument("--label", default="")
    ap.add_argument("--out", type=Path, default=ROOT / "docs/bench/results.jsonl")
    args = ap.parse_args()
    pynvml.nvmlInit()
    handle = pynvml.nvmlDeviceGetHandleByIndex(0)
    name = pynvml.nvmlDeviceGetName(handle)
    meta = {"gpu": name.decode() if isinstance(name, bytes) else name,
            "driver": pynvml.nvmlSystemGetDriverVersion(), "power_limit_w": pynvml.nvmlDeviceGetEnforcedPowerLimit(handle) / 1000,
            **cuda_engine.versions(), "table_size": N, "height": HEIGHT, "seconds": args.seconds, "warmup": args.warmup,
            "label": args.label, "time": time.strftime("%Y-%m-%dT%H:%M:%S")}
    print(json.dumps(meta))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    results = []
    order = [b for _ in range(args.rounds) for b in args.backends.split(",")]
    for i, b in enumerate(order):
        if i:
            time.sleep(args.cooldown)
        r = trial(b, args.seconds, args.warmup, handle)
        r.update(round=i // len(args.backends.split(",")) + 1, **meta)
        results.append(r)
        with open(args.out, "a") as fh:
            fh.write(json.dumps(r) + "\n")
        print(f"{b:<7} round {r['round']}: {r['hashrate_mhs']:7.2f} MH/s | build {r['table_build_s']:.2f}s | "
              f"{r['power_avg_w']} W avg ({r['power_max_w']} max) | {r['khash_per_joule']} kH/J | "
              f"temp {r['temp_start_c']}->{r['temp_max_c']} C | SM {r['sm_mhz_avg']} MHz | util {r['util_avg']}% | "
              f"table VRAM {r['vram_table_mib']} MiB")
    for b in args.backends.split(","):
        rs = [r["hashrate_mhs"] for r in results if r["backend"] == b]
        print(f"SUMMARY {b}: mean {statistics.mean(rs):.2f} MH/s over {len(rs)} trials (min {min(rs):.2f}, max {max(rs):.2f})")


if __name__ == "__main__":
    main()
