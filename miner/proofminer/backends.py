"""GPU backend selection: OpenCL (any vendor; the proven default and fallback) or CUDA (NVIDIA).

Self-tests open engines with fallback disabled, so a test always exercises the backend it names.
The miner may fall back from CUDA to OpenCL only when started with `--backend auto`.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import cuda_engine
from . import engine as opencl_engine

BACKENDS = ("opencl", "cuda", "auto")


@dataclass
class Device:
    backend: str          # "opencl" or "cuda"
    index: int            # ordinal within that backend
    name: str
    handle: object        # pyopencl.Device or cuda_engine.CudaDevice


def list_devices(backend: str) -> list[Device]:
    if backend == "cuda":
        return [Device("cuda", d.index, d.name, d) for d in cuda_engine.list_devices()]
    return [Device("opencl", i, d.name.strip(), d) for i, d in enumerate(opencl_engine.list_devices())]


def resolve(backend: str, index: int, log=print) -> Device:
    """Picks device `index` for `backend`. 'auto' prefers CUDA and falls back to OpenCL."""
    if backend in ("cuda", "auto"):
        devs = list_devices("cuda")
        if index < len(devs):
            return devs[index]
        if backend == "cuda":
            raise RuntimeError(f"CUDA device {index} not available (cuda-python installed: {cuda_engine.AVAILABLE})")
        log(f"CUDA unavailable ({'no device' if cuda_engine.AVAILABLE else 'cuda-python not installed'}); using OpenCL")
    devs = list_devices("opencl")
    if index >= len(devs):
        raise RuntimeError(f"OpenCL GPU {index} not found ({len(devs)} available)")
    return devs[index]


def open_engine(dev: Device, table_size: int, fallback: bool = False, log=print):
    """Opens an engine on `dev`. With fallback=True a CUDA load/compile failure falls back to the OpenCL
    device with the same name; with fallback=False (self-tests) the failure is raised."""
    if dev.backend == "cuda":
        try:
            return cuda_engine.CudaEngine(dev.handle, table_size)
        except Exception as exc:
            if not fallback:
                raise
            match = [d for d in list_devices("opencl") if d.name == dev.name]
            if not match:
                raise
            log(f"CUDA engine failed ({str(exc).splitlines()[0][:120]}); falling back to OpenCL on {dev.name}")
            dev = match[0]
    return opencl_engine.GpuEngine(dev.handle, table_size)
