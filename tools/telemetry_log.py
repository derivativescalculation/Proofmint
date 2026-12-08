"""Samples NVML telemetry to CSV at a fixed interval (for long stability runs).

    python tools/telemetry_log.py --out deployments/stability/telemetry.csv --interval 30 --duration 90000
"""
from __future__ import annotations

import argparse
import csv
import time
from pathlib import Path

import pynvml


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--interval", type=float, default=30)
    ap.add_argument("--duration", type=float, default=90000)
    ap.add_argument("--index", type=int, default=0)
    args = ap.parse_args()
    pynvml.nvmlInit()
    h = pynvml.nvmlDeviceGetHandleByIndex(args.index)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    fields = ["time", "power_w", "temp_c", "fan_pct", "sm_mhz", "mem_mhz", "util_pct", "vram_used_mib", "throttle_reasons"]
    with open(args.out, "a", newline="") as fh:
        w = csv.writer(fh)
        if fh.tell() == 0:
            w.writerow(fields)
        end = time.time() + args.duration
        while time.time() < end:
            row = [time.strftime("%Y-%m-%dT%H:%M:%S")]
            for fn in (lambda: pynvml.nvmlDeviceGetPowerUsage(h) / 1000,
                       lambda: pynvml.nvmlDeviceGetTemperature(h, pynvml.NVML_TEMPERATURE_GPU),
                       lambda: pynvml.nvmlDeviceGetFanSpeed(h),
                       lambda: pynvml.nvmlDeviceGetClockInfo(h, pynvml.NVML_CLOCK_SM),
                       lambda: pynvml.nvmlDeviceGetClockInfo(h, pynvml.NVML_CLOCK_MEM),
                       lambda: pynvml.nvmlDeviceGetUtilizationRates(h).gpu,
                       lambda: pynvml.nvmlDeviceGetMemoryInfo(h).used // 2**20,
                       lambda: hex(pynvml.nvmlDeviceGetCurrentClocksThrottleReasons(h))):
                try:
                    row.append(fn())
                except pynvml.NVMLError:
                    row.append("")
            w.writerow(row)
            fh.flush()
            time.sleep(args.interval)


if __name__ == "__main__":
    main()
