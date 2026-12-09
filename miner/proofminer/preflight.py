"""Memory pre-flight checks run before any GPU table is allocated.

On Windows, the NVIDIA OpenCL driver backs each GPU buffer with system commit charge. When commit is
nearly exhausted, table allocation fails (CL_MEM_OBJECT_ALLOCATION_FAILURE) and host libraries crash.
These checks measure what is available and refuse to start with an exact explanation. They never stop
or modify other processes.
"""
from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass, field

GIB = 1 << 30
MIB = 1 << 20
ELEMENT_BYTES = 32

# Margins on top of the table itself: kernel/queue/driver overhead on the GPU, and Python/NumPy/web3
# plus the driver's staging on the host.
# Measured (packaged miner 1.0.2, GTX 1660 SUPER, NVML peak during a self-test): 2,101 MiB in total for a
# 2,048 MiB table, i.e. 53 MiB of context, kernels and buffers. 128 MiB leaves more than twice that.
VRAM_MARGIN = 128 * MIB
COMMIT_MARGIN = 1 * GIB
RAM_MIN_AVAILABLE = 1 * GIB


@dataclass
class HostMemory:
    ram_total: int
    ram_available: int
    commit_limit: int
    commit_available: int


@dataclass
class PreflightResult:
    ok: bool
    table_bytes: int
    host: HostMemory | None
    vram_total: int | None
    vram_free: int | None
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def report(self) -> str:
        def g(x):
            return "n/a" if x is None else f"{x / GIB:.2f} GiB"

        lines = [f"memory pre-flight: table {g(self.table_bytes)}"]
        if self.host:
            lines.append(f"  host RAM available {g(self.host.ram_available)} of {g(self.host.ram_total)}; "
                         f"commit available {g(self.host.commit_available)} of {g(self.host.commit_limit)}")
        lines.append(f"  GPU VRAM free {g(self.vram_free)} of {g(self.vram_total)}")
        lines += [f"  note: {n}" for n in self.notes]
        lines += [f"  PROBLEM: {p}" for p in self.problems]
        lines.append("  result: " + ("OK" if self.ok else "NOT ENOUGH MEMORY - mining not started"))
        return "\n".join(lines)


def host_memory() -> HostMemory | None:
    if sys.platform == "win32":
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return None
        # ullTotalPageFile / ullAvailPageFile are the system commit limit / available commit.
        return HostMemory(st.ullTotalPhys, st.ullAvailPhys, st.ullTotalPageFile, st.ullAvailPageFile)
    try:
        info = {}
        with open("/proc/meminfo") as fh:
            for line in fh:
                k, v = line.split(":", 1)
                info[k] = int(v.split()[0]) * 1024
        commit_avail = info["CommitLimit"] - info["Committed_AS"]
        return HostMemory(info["MemTotal"], info["MemAvailable"], info["CommitLimit"], commit_avail)
    except Exception:
        return None


def gpu_memory(device_name: str, ordinal: int = 0) -> tuple[int | None, int | None]:
    try:
        import pynvml

        pynvml.nvmlInit()
        matches = []
        for i in range(pynvml.nvmlDeviceGetCount()):
            h = pynvml.nvmlDeviceGetHandleByIndex(i)
            name = pynvml.nvmlDeviceGetName(h)
            name = name.decode() if isinstance(name, bytes) else name
            if name.strip() == device_name.strip():
                matches.append(h)
        if not matches:
            return None, None
        mem = pynvml.nvmlDeviceGetMemoryInfo(matches[min(ordinal, len(matches) - 1)])
        return mem.total, mem.free
    except Exception:
        return None, None


def check(table_size: int, device_name: str, ordinal: int = 0, gpu_tables: int = 1,
          host_tables: int = 1) -> PreflightResult:
    """Checks one GPU. `gpu_tables` tables will live on this GPU (normally 1); `host_tables` tables in total are
    backed by system commit (one per mining device on Windows)."""
    table = table_size * ELEMENT_BYTES
    host = host_memory()
    vram_total, vram_free = gpu_memory(device_name, ordinal)
    res = PreflightResult(True, table, host, vram_total, vram_free)
    if gpu_tables > 1:
        res.notes.append(f"{gpu_tables} tables on this GPU (it is listed more than once)")
    if vram_free is not None:
        need = table * gpu_tables + VRAM_MARGIN
        if vram_free < need:
            res.problems.append(f"GPU has {vram_free / GIB:.2f} GiB free VRAM; the table needs {need / GIB:.2f} GiB "
                                f"including margin. Close GPU-heavy applications (browsers, games, overlays) and retry.")
    else:
        res.notes.append("VRAM could not be measured (non-NVIDIA or NVML unavailable); relying on the driver")
    if host is not None:
        need = table * host_tables + COMMIT_MARGIN
        if host.commit_available < need:
            res.problems.append(f"system commit available is {host.commit_available / GIB:.2f} GiB; the GPU driver backs "
                                f"the table with commit, so {need / GIB:.2f} GiB is needed. Close memory-heavy "
                                f"applications or enlarge the page file, then retry.")
        if host.ram_available < RAM_MIN_AVAILABLE:
            res.problems.append(f"only {host.ram_available / GIB:.2f} GiB RAM available (need {RAM_MIN_AVAILABLE / GIB:.0f} GiB)")
    else:
        res.notes.append("host memory could not be measured")
    res.ok = not res.problems
    return res
