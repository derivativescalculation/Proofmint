"""OpenCL Autolykos v2 engine: builds the table on the GPU and searches nonces."""
from __future__ import annotations

import gc
import struct
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pyopencl as cl

CHUNK_LOG2 = 24
CHUNK = 1 << CHUNK_LOG2
MAX_CHUNKS = 8
ELEMENT_BYTES = 32
MAX_TABLE_SIZE = CHUNK * MAX_CHUNKS
KERNEL_PATH = Path(__file__).with_name("kernels") / "autolykos2.cl"

# Windows resets the GPU driver if a single kernel runs for more than ~2 s (TDR), so long
# work is split into launches that each target well under that.
TABLE_LAUNCH = 1 << 19
TARGET_LAUNCH_SECONDS = 0.25


def list_devices() -> list[cl.Device]:
    return [d for p in cl.get_platforms() for d in p.get_devices(device_type=cl.device_type.GPU)]


def _ulong4(words: tuple[int, int, int, int]) -> np.ndarray:
    import pyopencl.cltypes as clt

    v = np.zeros(1, dtype=clt.ulong4)
    for i, w in enumerate(words):
        v[0][f"s{i}"] = w
    return v[0]


def msg_words(header: bytes) -> tuple[int, int, int, int]:
    """32-byte message as four little-endian 64-bit words (BLAKE2b message layout)."""
    return struct.unpack("<4Q", header)


def target_limbs(target: int) -> tuple[int, int, int, int]:
    """256-bit target as big-endian 64-bit limbs (most significant first)."""
    return struct.unpack(">4Q", min(target, (1 << 256) - 1).to_bytes(32, "big"))


@dataclass
class SearchResult:
    nonces: list[int]
    hashes: int
    seconds: float
    overflow: int = 0  # valid solutions found but not recorded because more than max_out appeared in one launch


class GpuEngine:
    def __init__(self, device: cl.Device, table_size: int):
        if not 0 < table_size <= MAX_TABLE_SIZE:
            raise ValueError(f"table size must be in (0, {MAX_TABLE_SIZE}]")
        needed = table_size * ELEMENT_BYTES
        if needed > device.global_mem_size * 0.9:
            raise RuntimeError(
                f"{device.name}: table needs {needed / 2**30:.2f} GiB, device has {device.global_mem_size / 2**30:.2f} GiB"
            )
        self.device = device
        self.table_size = table_size
        self.ctx = cl.Context([device])
        self.program = cl.Program(self.ctx, KERNEL_PATH.read_text()).build(options=["-cl-std=CL1.2"])
        self._gen = cl.Kernel(self.program, "gen_table")
        self._search = cl.Kernel(self.program, "search")
        self._hits = cl.Kernel(self.program, "hits")

        self.max_out = 1024
        self.table_height: int | None = None
        self.batch = 1 << 20
        self._alloc()

    def _alloc(self) -> None:
        mf = cl.mem_flags
        self.queue = cl.CommandQueue(self.ctx)
        self.chunks: list[cl.Buffer] = []
        for c in range((self.table_size + CHUNK - 1) // CHUNK):
            elems = min(CHUNK, self.table_size - c * CHUNK)
            self.chunks.append(cl.Buffer(self.ctx, mf.READ_WRITE, elems * ELEMENT_BYTES))
        dummy = cl.Buffer(self.ctx, mf.READ_ONLY, ELEMENT_BYTES)
        self._table_args = self.chunks + [dummy] * (MAX_CHUNKS - len(self.chunks))
        self._count = cl.Buffer(self.ctx, mf.READ_WRITE, 4)
        self._nonces = cl.Buffer(self.ctx, mf.WRITE_ONLY, 8 * self.max_out)

    def close(self) -> None:
        """Releases GPU memory now instead of waiting for garbage collection."""
        try:
            self.queue.finish()
        except cl.Error:
            pass
        for buf in {id(b): b for b in self._table_args + [self._count, self._nonces]}.values():
            try:
                buf.release()
            except cl.Error:
                pass
        self.chunks, self._table_args, self.table_height = [], [], None

    def destroy(self) -> None:
        """Releases buffers and the whole OpenCL context. The NVIDIA driver only fully
        returns a large table's memory once its context is gone."""
        self.close()
        self._gen = self._search = self._hits = self.program = self.queue = self.ctx = None
        gc.collect()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.destroy()

    # -- table ---------------------------------------------------------------------------------
    def build_table(self, height: int, progress=None, attempts: int = 6, log=None) -> float:
        """Builds the table for `height`. On Windows, other applications can briefly hold enough
        VRAM that the driver refuses the 2+ GiB table (MEM_OBJECT_ALLOCATION_FAILURE). That is
        retried with backoff after reallocating all buffers. It is never ignored."""
        for attempt in range(1, attempts + 1):
            try:
                return self._build_table(height, progress)
            except (cl.MemoryError, cl.RuntimeError) as exc:
                if attempt == attempts:
                    raise
                wait = min(2 ** attempt, 30)
                if log:
                    log(f"  GPU allocation failed ({exc.code if hasattr(exc, 'code') else exc}); retry {attempt}/{attempts - 1} in {wait}s")
                self.close()
                time.sleep(wait)
                self._alloc()
        raise AssertionError("unreachable")

    def _build_table(self, height: int, progress=None) -> float:
        self.table_height = None
        start = time.perf_counter()
        done = 0
        for c, buf in enumerate(self.chunks):
            elems = min(CHUNK, self.table_size - c * CHUNK)
            for off in range(0, elems, TABLE_LAUNCH):
                count = min(TABLE_LAUNCH, elems - off)
                self._gen.set_args(buf, np.uint32(off), np.uint32(c * CHUNK + off), np.uint32(count), np.uint32(height))
                cl.enqueue_nd_range_kernel(self.queue, self._gen, (_round_up(count, 256),), (256,))
                self.queue.finish()
                done += count
                if progress:
                    progress(done / self.table_size)
        self.table_height = height
        return time.perf_counter() - start

    def read_elements(self, indexes: list[int]) -> list[int]:
        """Reads table elements back as integers (for self-tests)."""
        out = []
        for j in indexes:
            raw = np.empty(4, dtype=np.uint64)
            cl.enqueue_copy(self.queue, raw, self.chunks[j >> CHUNK_LOG2], src_offset=(j & (CHUNK - 1)) * ELEMENT_BYTES)
            out.append(sum(int(raw[k]) << (64 * k) for k in range(4)))
        return out

    # -- search --------------------------------------------------------------------------------
    def hits(self, header: bytes, nonce_base: int, count: int) -> list[int]:
        out = cl.Buffer(self.ctx, cl.mem_flags.WRITE_ONLY, 32 * count)
        self._hits.set_args(*self._table_args, np.uint32(self.table_size), _ulong4(msg_words(header)),
                            np.uint64(nonce_base), out)
        cl.enqueue_nd_range_kernel(self.queue, self._hits, (count,), None)
        raw = np.empty(4 * count, dtype=np.uint64)
        cl.enqueue_copy(self.queue, raw, out)
        return [int.from_bytes(struct.pack(">4Q", *(int(x) for x in raw[4 * i:4 * i + 4])), "big") for i in range(count)]

    def search(self, header: bytes, target: int, nonce_base: int, count: int | None = None) -> SearchResult:
        if self.table_height is None:
            raise RuntimeError("build_table() first")
        count = count or self.batch
        cl.enqueue_fill_buffer(self.queue, self._count, np.uint32(0), 0, 4)
        self._search.set_args(*self._table_args, np.uint32(self.table_size), _ulong4(msg_words(header)),
                              np.uint64(nonce_base), _ulong4(target_limbs(target)), self._count, self._nonces,
                              np.uint32(self.max_out))
        t0 = time.perf_counter()
        cl.enqueue_nd_range_kernel(self.queue, self._search, (count,), (256,))
        found = np.empty(1, dtype=np.uint32)
        cl.enqueue_copy(self.queue, found, self._count)
        n = min(int(found[0]), self.max_out)
        nonces: list[int] = []
        if n:
            raw = np.empty(n, dtype=np.uint64)
            cl.enqueue_copy(self.queue, raw, self._nonces)
            nonces = sorted(int(x) for x in raw)
        return SearchResult(nonces, count, time.perf_counter() - t0, max(0, int(found[0]) - self.max_out))

    def autotune(self, header: bytes = bytes(32)) -> int:
        """Grows the batch until one launch takes about TARGET_LAUNCH_SECONDS. Returns hashes/s."""
        self.batch = 1 << 18
        rate = 0.0
        while True:
            r = self.search(header, 0, 0, self.batch)
            rate = r.hashes / r.seconds
            if r.seconds >= TARGET_LAUNCH_SECONDS / 2 or self.batch >= 1 << 26:
                break
            self.batch <<= 1
        return int(rate)


def _round_up(x: int, m: int) -> int:
    return (x + m - 1) // m * m
