"""CUDA Autolykos v2 engine (NVIDIA), same interface as the OpenCL GpuEngine.

The kernel (kernels/autolykos2.cu) is compiled at runtime with NVRTC from the `nvidia-cuda-nvrtc-cu12`
pip package into native code for the device's architecture (e.g. sm_75 on Turing). Nothing system-wide
is required beyond the NVIDIA driver. A downloadable miner would still have to ship the NVRTC DLL, or
precompiled PTX/cubin built with the full CUDA toolkit (see docs/STEP3_CUDA.md).

Each engine owns its device's primary context and makes it current on every call, so engines for
different GPUs can be driven from independent threads.
"""
from __future__ import annotations

import gc
import hashlib
import struct
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

try:
    from cuda.bindings import driver as cu
    from cuda.bindings import nvrtc
    AVAILABLE = True
except Exception:  # cuda-python not installed: the OpenCL backend remains available
    AVAILABLE = False

KERNEL_PATH = Path(__file__).with_name("kernels") / "autolykos2.cu"
ELEMENT_BYTES = 32
TABLE_LAUNCH = 1 << 19          # elements per table launch, well under the Windows 2 s TDR limit
TARGET_LAUNCH_SECONDS = 0.25
BLOCK = 256
_compiled: dict[tuple, bytes] = {}


class CudaError(RuntimeError):
    pass


def _ok(res):
    err = res[0]
    if int(err) != 0:
        name = err.name if hasattr(err, "name") else str(err)
        raise CudaError(name)
    if len(res) == 1:
        return None
    return res[1] if len(res) == 2 else res[1:]


@dataclass
class SearchResult:
    nonces: list[int]
    hashes: int
    seconds: float
    overflow: int = 0  # valid solutions found but not recorded because more than max_out appeared in one launch


@dataclass
class CudaDevice:
    index: int
    name: str
    compute_capability: tuple[int, int]
    total_mem: int
    backend: str = "cuda"


def list_devices() -> list[CudaDevice]:
    if not AVAILABLE:
        return []
    try:
        _ok(cu.cuInit(0))
        out = []
        for i in range(_ok(cu.cuDeviceGetCount())):
            d = _ok(cu.cuDeviceGet(i))
            name = _ok(cu.cuDeviceGetName(128, d)).split(b"\0")[0].decode()
            cc = (_ok(cu.cuDeviceGetAttribute(cu.CUdevice_attribute.CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MAJOR, d)),
                  _ok(cu.cuDeviceGetAttribute(cu.CUdevice_attribute.CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MINOR, d)))
            out.append(CudaDevice(i, name, cc, _ok(cu.cuDeviceTotalMem(d))))
        return out
    except CudaError:
        return []


def versions() -> dict:
    """Compiler and runtime versions, for benchmark records."""
    _ok(cu.cuInit(0))
    drv = _ok(cu.cuDriverGetVersion())
    nv = _ok(nvrtc.nvrtcVersion())
    return {"driver_cuda": f"{drv // 1000}.{drv % 1000 // 10}", "nvrtc": f"{nv[0]}.{nv[1]}"}


def compile_kernel(arch: tuple[int, int], extra: tuple[str, ...] = ()) -> tuple[bytes, float]:
    src = KERNEL_PATH.read_bytes()
    key = (hashlib.sha256(src).hexdigest(), arch, extra)
    if key in _compiled:
        return _compiled[key], 0.0
    t0 = time.perf_counter()
    prog = _ok(nvrtc.nvrtcCreateProgram(src, b"autolykos2.cu", 0, [], []))
    opts = [f"--gpu-architecture=sm_{arch[0]}{arch[1]}".encode(), b"-std=c++17", *[o.encode() for o in extra]]
    res = nvrtc.nvrtcCompileProgram(prog, len(opts), opts)
    if int(res[0]) != 0:
        log_size = _ok(nvrtc.nvrtcGetProgramLogSize(prog))
        log = b" " * log_size
        nvrtc.nvrtcGetProgramLog(prog, log)
        raise CudaError(f"NVRTC compilation failed:\n{log.decode(errors='replace')}")
    size = _ok(nvrtc.nvrtcGetCUBINSize(prog))
    cubin = b" " * size
    _ok(nvrtc.nvrtcGetCUBIN(prog, cubin))
    _ok(nvrtc.nvrtcDestroyProgram(prog))
    _compiled[key] = cubin
    return cubin, time.perf_counter() - t0


def _msg_words(header: bytes) -> tuple[int, int, int, int]:
    return struct.unpack("<4Q", header)


def _target_limbs(target: int) -> tuple[int, int, int, int]:
    return struct.unpack(">4Q", min(target, (1 << 256) - 1).to_bytes(32, "big"))


class CudaEngine:
    def __init__(self, device: CudaDevice | int, table_size: int, compile_options: tuple[str, ...] = ()):
        if not AVAILABLE:
            raise CudaError("cuda-python is not installed")
        _ok(cu.cuInit(0))
        if isinstance(device, int):
            device = list_devices()[device]
        self.device = device
        self.name = device.name
        self.table_size = table_size
        needed = table_size * ELEMENT_BYTES
        if needed > device.total_mem * 0.9:
            raise CudaError(f"{device.name}: table needs {needed / 2**30:.2f} GiB, device has {device.total_mem / 2**30:.2f} GiB")
        self._dev = _ok(cu.cuDeviceGet(device.index))
        self.ctx = _ok(cu.cuDevicePrimaryCtxRetain(self._dev))
        self._current()
        self.cubin, self.compile_seconds = compile_kernel(device.compute_capability, compile_options)
        self.module = _ok(cu.cuModuleLoadData(self.cubin))
        self._gen = _ok(cu.cuModuleGetFunction(self.module, b"gen_table"))
        self._search = _ok(cu.cuModuleGetFunction(self.module, b"search"))
        self._hits = _ok(cu.cuModuleGetFunction(self.module, b"hits"))
        self.stream = _ok(cu.cuStreamCreate(0))
        self.max_out = 1024
        self.table_height: int | None = None
        self.batch = 1 << 20
        self.table = None
        self._alloc()

    # -- plumbing ----------------------------------------------------------------------------------
    def _current(self) -> None:
        _ok(cu.cuCtxSetCurrent(self.ctx))

    def _alloc(self) -> None:
        self._current()
        self.table = _ok(cu.cuMemAlloc(self.table_size * ELEMENT_BYTES))
        self._count = _ok(cu.cuMemAlloc(4))
        self._nonces = _ok(cu.cuMemAlloc(8 * self.max_out))

    def _launch(self, fn, grid: int, block: int, args: list) -> None:
        holders = []
        for kind, value in args:
            if kind == "ptr":
                holders.append(np.array([int(value)], dtype=np.uint64))
            elif kind == "u32":
                holders.append(np.array([value], dtype=np.uint32))
            else:
                holders.append(np.array([value], dtype=np.uint64))
        ptrs = np.array([h.ctypes.data for h in holders], dtype=np.uint64)
        _ok(cu.cuLaunchKernel(fn, grid, 1, 1, block, 1, 1, 0, self.stream, ptrs.ctypes.data, 0))

    def _sync(self) -> None:
        _ok(cu.cuStreamSynchronize(self.stream))

    def close(self) -> None:
        if self.table is None:
            return
        self._current()
        try:
            self._sync()
        except CudaError:
            pass
        for p in (self.table, self._count, self._nonces):
            try:
                cu.cuMemFree(p)
            except Exception:
                pass
        self.table = None
        self.table_height = None

    def destroy(self) -> None:
        self.close()
        if self.module is not None:
            self._current()
            cu.cuStreamDestroy(self.stream)
            cu.cuModuleUnload(self.module)
            cu.cuDevicePrimaryCtxRelease(self._dev)
            self.module = None
        gc.collect()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.destroy()

    # -- table -------------------------------------------------------------------------------------
    def build_table(self, height: int, progress=None, attempts: int = 6, log=None) -> float:
        for attempt in range(1, attempts + 1):
            try:
                return self._build_table(height, progress)
            except CudaError as exc:
                if attempt == attempts or "OUT_OF_MEMORY" not in str(exc):
                    raise
                wait = min(2 ** attempt, 30)
                if log:
                    log(f"  CUDA allocation failed ({exc}); retry {attempt}/{attempts - 1} in {wait}s")
                self.close()
                time.sleep(wait)
                self._alloc()
        raise AssertionError("unreachable")

    def _build_table(self, height: int, progress=None) -> float:
        self._current()
        self.table_height = None
        start = time.perf_counter()
        for off in range(0, self.table_size, TABLE_LAUNCH):
            count = min(TABLE_LAUNCH, self.table_size - off)
            self._launch(self._gen, (count + BLOCK - 1) // BLOCK, BLOCK,
                         [("ptr", self.table), ("u32", off), ("u32", count), ("u32", height)])
            self._sync()
            if progress:
                progress((off + count) / self.table_size)
        self.table_height = height
        return time.perf_counter() - start

    def read_elements(self, indexes: list[int]) -> list[int]:
        self._current()
        out = []
        for j in indexes:
            raw = np.empty(4, dtype=np.uint64)
            _ok(cu.cuMemcpyDtoH(raw.ctypes.data, int(self.table) + j * ELEMENT_BYTES, 32))
            out.append(sum(int(raw[k]) << (64 * k) for k in range(4)))
        return out

    # -- search ------------------------------------------------------------------------------------
    def _common(self, header: bytes) -> list:
        mw = _msg_words(header)
        return [("ptr", self.table), ("u32", self.table_size), ("u64", mw[0]), ("u64", mw[1]),
                ("u64", mw[2]), ("u64", mw[3])]

    def hits(self, header: bytes, nonce_base: int, count: int) -> list[int]:
        self._current()
        out = _ok(cu.cuMemAlloc(32 * count))
        try:
            self._launch(self._hits, (count + BLOCK - 1) // BLOCK, BLOCK,
                         self._common(header) + [("u64", nonce_base), ("u32", count), ("ptr", out)])
            self._sync()
            raw = np.empty(4 * count, dtype=np.uint64)
            _ok(cu.cuMemcpyDtoH(raw.ctypes.data, out, raw.nbytes))
        finally:
            cu.cuMemFree(out)
        return [int.from_bytes(struct.pack(">4Q", *(int(x) for x in raw[4 * i:4 * i + 4])), "big") for i in range(count)]

    def search(self, header: bytes, target: int, nonce_base: int, count: int | None = None) -> SearchResult:
        if self.table_height is None:
            raise RuntimeError("build_table() first")
        self._current()
        count = count or self.batch
        zero = np.zeros(1, dtype=np.uint32)
        _ok(cu.cuMemcpyHtoDAsync(self._count, zero.ctypes.data, 4, self.stream))
        t = _target_limbs(target)
        t0 = time.perf_counter()
        self._launch(self._search, count // BLOCK, BLOCK,
                     self._common(header) + [("u64", nonce_base), ("u64", t[0]), ("u64", t[1]), ("u64", t[2]),
                                             ("u64", t[3]), ("ptr", self._count), ("ptr", self._nonces),
                                             ("u32", self.max_out)])
        found = np.empty(1, dtype=np.uint32)
        _ok(cu.cuMemcpyDtoHAsync(found.ctypes.data, self._count, 4, self.stream))
        self._sync()
        n = min(int(found[0]), self.max_out)
        nonces: list[int] = []
        if n:
            raw = np.empty(n, dtype=np.uint64)
            _ok(cu.cuMemcpyDtoH(raw.ctypes.data, self._nonces, 8 * n))
            nonces = sorted(int(x) for x in raw)
        return SearchResult(nonces, count, time.perf_counter() - t0, max(0, int(found[0]) - self.max_out))

    def autotune(self, header: bytes = bytes(32)) -> int:
        """Grows the batch (a multiple of the block size) until one launch takes ~TARGET_LAUNCH_SECONDS/2+."""
        self.batch = 1 << 18
        rate = 0.0
        while True:
            r = self.search(header, 0, 0, self.batch)
            rate = r.hashes / r.seconds
            if r.seconds >= TARGET_LAUNCH_SECONDS / 2 or self.batch >= 1 << 26:
                break
            self.batch <<= 1
        return int(rate)
