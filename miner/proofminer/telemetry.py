"""GPU telemetry via NVML (NVIDIA). Other vendors report None until their backends are added."""
from __future__ import annotations

from dataclasses import dataclass

try:
    import pynvml

    pynvml.nvmlInit()
    _NVML = True
except Exception:  # NVML missing or no NVIDIA driver
    _NVML = False


@dataclass
class Reading:
    temperature_c: int | None = None
    power_w: float | None = None
    power_limit_w: float | None = None
    vram_used_mib: int | None = None
    vram_total_mib: int | None = None
    utilization_pct: int | None = None
    fan_pct: int | None = None
    core_mhz: int | None = None
    mem_mhz: int | None = None

    def short(self) -> str:
        parts = []
        if self.temperature_c is not None:
            parts.append(f"{self.temperature_c}C")
        if self.power_w is not None:
            parts.append(f"{self.power_w:.0f}W")
        if self.fan_pct is not None:
            parts.append(f"fan {self.fan_pct}%")
        if self.vram_used_mib is not None:
            parts.append(f"VRAM {self.vram_used_mib}/{self.vram_total_mib} MiB")
        return " ".join(parts) or "telemetry n/a"


class Telemetry:
    """Matches an OpenCL device to an NVML handle by name (first unused match)."""

    def __init__(self, device_name: str, ordinal: int = 0):
        self.handle = None
        if not _NVML:
            return
        matches = []
        for i in range(pynvml.nvmlDeviceGetCount()):
            h = pynvml.nvmlDeviceGetHandleByIndex(i)
            name = pynvml.nvmlDeviceGetName(h)
            if isinstance(name, bytes):
                name = name.decode()
            if name.strip() == device_name.strip():
                matches.append(h)
        if matches:
            self.handle = matches[min(ordinal, len(matches) - 1)]

    def read(self) -> Reading:
        if self.handle is None:
            return Reading()
        r = Reading()
        h = self.handle
        for attr, fn in (
            ("temperature_c", lambda: pynvml.nvmlDeviceGetTemperature(h, pynvml.NVML_TEMPERATURE_GPU)),
            ("power_w", lambda: pynvml.nvmlDeviceGetPowerUsage(h) / 1000),
            ("power_limit_w", lambda: pynvml.nvmlDeviceGetEnforcedPowerLimit(h) / 1000),
            ("utilization_pct", lambda: pynvml.nvmlDeviceGetUtilizationRates(h).gpu),
            ("fan_pct", lambda: pynvml.nvmlDeviceGetFanSpeed(h)),
            ("core_mhz", lambda: pynvml.nvmlDeviceGetClockInfo(h, pynvml.NVML_CLOCK_GRAPHICS)),
            ("mem_mhz", lambda: pynvml.nvmlDeviceGetClockInfo(h, pynvml.NVML_CLOCK_MEM)),
        ):
            try:
                setattr(r, attr, fn())
            except Exception:
                pass
        try:
            mem = pynvml.nvmlDeviceGetMemoryInfo(h)
            r.vram_used_mib, r.vram_total_mib = mem.used // 2**20, mem.total // 2**20
        except Exception:
            pass
        return r
