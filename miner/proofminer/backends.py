"""GPU backend selection: OpenCL (any vendor; the proven default and fallback) or CUDA (NVIDIA).

Self-tests open engines with fallback disabled, so a test always exercises the backend it names.
The miner may fall back from CUDA to OpenCL only when started with `--backend auto`.

OpenCL can list one physical GPU several times (the vendor's platform plus Microsoft's OpenCLOn12 layer, or
two vendor runtimes). Such duplicates are dropped, so "all" never builds two tables on one GPU.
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
    integrated: bool = False   # shares system memory (CL_DEVICE_HOST_UNIFIED_MEMORY): an iGPU or APU
    mem: int | None = None     # global memory in bytes
    pci: str | None = None     # PCI location when the driver reports it
    platform: str = ""


def _attr(obj, name: str):
    """pyopencl raises for attributes the driver does not support; treat that as unknown."""
    try:
        return getattr(obj, name)
    except Exception:
        return None


def opencl_pci_id(d) -> str | None:
    """PCI bus:device.function from the Khronos, NVIDIA or AMD extension, or None."""
    khr = _attr(d, "pci_bus_info_khr")
    if khr is not None:
        try:
            return f"{khr.pci_domain:04x}:{khr.pci_bus:02x}:{khr.pci_device:02x}.{khr.pci_function}"
        except Exception:
            pass
    bus = _attr(d, "pci_bus_id_nv")
    if bus is not None:
        slot = _attr(d, "pci_slot_id_nv") or 0
        return f"0000:{int(bus):02x}:{int(slot) >> 3:02x}.{int(slot) & 7}"
    topo = _attr(d, "topology_amd")
    if topo is not None:
        try:
            return f"0000:{topo.bus:02x}:{topo.device:02x}.{topo.function}"
        except Exception:
            pass
    return None


def _platform_name(d) -> str:
    p = _attr(d, "platform")
    return (_attr(p, "name") or "").strip() if p is not None else ""


def _is_on12(platform: str) -> bool:
    return "openclon12" in platform.lower().replace(" ", "")


def describe_opencl(d) -> dict:
    return {"name": (_attr(d, "name") or "").strip(), "platform": _platform_name(d), "mem": _attr(d, "global_mem_size"),
            "pci": opencl_pci_id(d), "integrated": bool(_attr(d, "host_unified_memory"))}


def _same_gpu(a: dict, b: dict) -> bool:
    if a["platform"] == b["platform"]:
        return False  # one platform never lists a GPU twice: equal names there are two identical cards
    if a["pci"] and b["pci"]:
        return a["pci"] == b["pci"]
    if a["name"] != b["name"]:
        return False
    if _is_on12(a["platform"]) or _is_on12(b["platform"]):
        return True  # Microsoft's OpenCLOn12 layer over a GPU the vendor platform already lists
    return a["mem"] == b["mem"]


def dedupe_opencl(devs: list) -> list:
    """Drops repeated listings of one physical GPU across OpenCL platforms (PCI id where reported, otherwise
    name and memory size; OpenCLOn12 copies lose to the vendor's platform). Keeps the original order."""
    info = [describe_opencl(d) for d in devs]
    order = sorted(range(len(devs)), key=lambda i: (_is_on12(info[i]["platform"]), i))
    kept: list[int] = []
    for i in order:
        if not any(_same_gpu(info[i], info[k]) for k in kept):
            kept.append(i)
    return [devs[i] for i in sorted(kept)]


def list_devices(backend: str) -> list[Device]:
    if backend == "cuda":
        return [Device("cuda", d.index, d.name, d, mem=d.total_mem, platform="CUDA") for d in cuda_engine.list_devices()]
    out = []
    for i, d in enumerate(dedupe_opencl(opencl_engine.list_devices())):
        inf = describe_opencl(d)
        out.append(Device("opencl", i, inf["name"], d, inf["integrated"], inf["mem"], inf["pci"], inf["platform"]))
    return out


def prefer_discrete(devs: list[Device]) -> tuple[list[Device], list[Device]]:
    """(devices to mine on, integrated GPUs skipped). Integrated GPUs are used only if nothing else exists."""
    discrete = [d for d in devs if not d.integrated]
    if discrete:
        return discrete, [d for d in devs if d.integrated]
    return list(devs), []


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
