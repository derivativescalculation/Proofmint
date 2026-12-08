# Step 3 — CUDA backend (NVIDIA) on GTX 1660 SUPER

Date: 2026-12-08. Branch: `step3-cuda`. All numbers below are **measured**. None are theoretical.

## Result

| | OpenCL (existing) | CUDA (final kernel O1) |
|---|---|---|
| Correctness | 10/10 shared vectors incl. Ergo | 10/10 shared vectors incl. Ergo; bit-identical to OpenCL on 1,000,000 hits; identical `search()` solution sets |
| Sustained hashrate (2 × 120 s, interleaved) | **47.16 MH/s** | **39.38 MH/s** |
| Table build (2^26, 2 GiB) | 3.38–3.42 s | 3.30–3.32 s |
| Board power (avg) | 98–101 W | 102–104 W |
| Efficiency | 465–480 kH/J | 379–385 kH/J |
| Peak temperature | 73–75 °C | 75–76 °C |
| VRAM for the table | 2,110 MiB | 2,112 MiB |

**Decision: OpenCL stays the default backend.** CUDA is a verified alternative (`--backend cuda`, or
`--backend auto` with OpenCL fallback). Per the owner's instruction, optimization stopped once a further
attempt measured slower, rather than continuing indefinitely.

## Optimization history (each step re-verified before benchmarking)

| Version | Change | ptxas (`search`) | Measured | Kept |
|---|---|---|---|---|
| v1 | literal port of the OpenCL kernel | 254 registers, 128-byte stack | 31.03 MH/s | no |
| O1 | BLAKE2b rounds with literal message indices | 71 registers, 0 stack | **39.38 MH/s** | **yes** |
| O2 | `__launch_bounds__(256,4)` (≤64 registers) | 64 registers, 8-byte spill | 35.15 MH/s | no (reverted) |

## Remaining bottlenecks (observed, not fixed)

- At the same clocks and the same utilisation, NVIDIA's OpenCL compiler produces faster code for this
  kernel than NVRTC does from the equivalent CUDA source: 64 registers without spills against 71. The
  likely difference is instruction scheduling for 64-bit BLAKE2b arithmetic, which Turing executes as
  32-bit pairs. Confirming it needs SASS-level profiling (Nsight Compute, part of the full toolkit).
- Each nonce makes 33 dependent random 32-byte table reads, so performance depends on occupancy and
  memory-level parallelism. Restructuring the loads (issuing all 32 index loads before summing) is the
  next candidate, if CUDA work resumes.

## Correctness evidence

- `proofminer --backend cuda selftest --vectors`: 10/10, including Ergo mainnet height 614400.
- `tools/crosscheck.py` (final kernel, seed 2881882584):
  - CUDA = OpenCL on 1,000,000 hits and 100,002 table elements;
  - CUDA = Python on 2,000 hits and 1,000 elements;
  - `search()` finds the same 4,127 solutions on CUDA and OpenCL over 16,777,216 nonces, with 318/318
    sampled solutions valid in Python;
  - CUDA, OpenCL, JavaScript and Solidity (anvil) agree with Python on 24/24 random cases.
- **Bug found and fixed:** when one launch found more than `max_out` (1024) solutions, the extras were
  dropped silently on both backends. Engines now report `overflow`, and the miner warns. This never
  happens at mining difficulties, but valid work is no longer lost silently.

## Proof acceptance (local chain, real submissions)

| Run | Backend | Proofs | Accepted | Rejected | Stale |
|---|---|---|---|---|---|
| Multi-worker test, 300 s, two beneficiaries | CUDA + OpenCL workers on one GPU | 19 | 19 | 0 | 0 |
| 24 h stability (in progress) | CUDA | see `deployments/stability/` | | | |

## Multi-GPU

`--devices 0,1 | all | cuda:0,opencl:0`. Each device gets its own worker thread, engine and context (a
CUDA primary context or an OpenCL context), its own table, and a disjoint nonce range (worker id in nonce
bits 59–62). Job refresh and transaction submission are shared. **Tested:** two workers with independent
contexts on the single available GPU (CUDA + OpenCL), 19/19 accepted, audit OK. **Not tested:** two or
more physical GPUs, because none is available here.

## Versions

| Component | Version |
|---|---|
| GPU | NVIDIA GeForce GTX 1660 SUPER (Turing, sm_75), 6 GB |
| Driver | 610.88 (CUDA 13.3 driver API) |
| NVRTC (pip `nvidia-cuda-nvrtc-cu12`) | 12.9.86, native `sm_75` cubin |
| `cuda-python` / `cuda-bindings` | 12.9.11 |
| pyopencl | 2026.1.5 |
| Python | 3.12.5, isolated `.venv-cuda` |

## Distribution note

The Python packages run the miner from source. A downloadable miner would still need to **ship the NVRTC
DLL** (~50 MB, redistributable under NVIDIA's EULA), or **precompiled cubin/PTX** built with the full CUDA
toolkit. The OpenCL backend has no such requirement: it uses the OpenCL driver every GPU vendor installs.

## Files

`miner/proofminer/kernels/autolykos2.cu`, `cuda_engine.py`, `backends.py`, `__main__.py` (DeviceWorker,
`--backend`, `--devices`), `tools/crosscheck.py`, `tools/bench_backends.py`, `tools/telemetry_log.py`,
`docs/bench/results.jsonl` (raw benchmark records).
