// ProofMint CUDA kernels: Autolykos v2 (Ergo) table generation and nonce search.
//
// Bit-exact with reference/autolykos2.py, kernels/autolykos2.cl (OpenCL) and
// contracts/src/lib/Autolykos2.sol. Same table layout as the OpenCL kernel: element j is four
// little-endian 64-bit limbs (s0 least significant) of the 248-bit value last31(H(BE32(j) || BE32(h) || M)).
// CUDA can allocate the whole table in one buffer, so there is no chunk switch.
//
// Version 1 was a direct port of the OpenCL kernel. Optimizations since then (each re-verified bit for bit):
//   O1: BLAKE2b rounds with literal message indices (removes local-memory spills).
//   O2 (__launch_bounds__(256,4), 64 registers + 8-byte spill) was measured slower (35.15 vs 39.38 MH/s) and reverted.

typedef unsigned long long u64;
typedef unsigned int u32;

struct __align__(32) Elem {
    u64 s0, s1, s2, s3;
};

__constant__ u64 IV[8] = {
    0x6a09e667f3bcc908ULL, 0xbb67ae8584caa73bULL, 0x3c6ef372fe94f82bULL, 0xa54ff53a5f1d36f1ULL,
    0x510e527fade682d1ULL, 0x9b05688c2b3e6c1fULL, 0x1f83d9abfb41bd6bULL, 0x5be0cd19137e2179ULL};

// BLAKE2b message schedule (RFC 7693 SIGMA), written out per round in ROUND() calls below so every
// message-word index is a compile-time constant and m[] stays in registers (v1 used a __constant__
// table, which forced m[] into local memory: 254 registers + 128-byte stack, measured with ptxas -v).

__device__ __forceinline__ u64 rotr64(u64 x, int n) {
    return (x >> n) | (x << (64 - n));
}

__device__ __forceinline__ u64 bswap64(u64 x) {
    u32 lo = (u32)x, hi = (u32)(x >> 32);
    return ((u64)__byte_perm(lo, 0, 0x0123) << 32) | (u64)__byte_perm(hi, 0, 0x0123);
}

__device__ __forceinline__ u32 bswap32(u32 x) {
    return __byte_perm(x, 0, 0x0123);
}

#define G(a, b, c, d, x, y)                     \
    a = a + b + (x); d = rotr64(d ^ a, 32);     \
    c = c + d;       b = rotr64(b ^ c, 24);     \
    a = a + b + (y); d = rotr64(d ^ a, 16);     \
    c = c + d;       b = rotr64(b ^ c, 63);

#define ROUND(s0, s1, s2, s3, s4, s5, s6, s7, s8, s9, s10, s11, s12, s13, s14, s15)     G(v[0], v[4], v[8], v[12], m[s0], m[s1]);                                          G(v[1], v[5], v[9], v[13], m[s2], m[s3]);                                          G(v[2], v[6], v[10], v[14], m[s4], m[s5]);                                         G(v[3], v[7], v[11], v[15], m[s6], m[s7]);                                         G(v[0], v[5], v[10], v[15], m[s8], m[s9]);                                         G(v[1], v[6], v[11], v[12], m[s10], m[s11]);                                       G(v[2], v[7], v[8], v[13], m[s12], m[s13]);                                        G(v[3], v[4], v[9], v[14], m[s14], m[s15]);

// BLAKE2b compression. `t` is the byte counter (all inputs here are < 2^64 bytes, so t_hi = 0).
__device__ __forceinline__ void compress(u64 h[8], const u64 m[16], u64 t, int last) {
    u64 v[16];
#pragma unroll
    for (int i = 0; i < 8; i++) {
        v[i] = h[i];
        v[i + 8] = IV[i];
    }
    v[12] ^= t;
    if (last) v[14] = ~v[14];
    ROUND(0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15);
    ROUND(14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3);
    ROUND(11, 8, 12, 0, 5, 2, 15, 13, 10, 14, 3, 6, 7, 1, 9, 4);
    ROUND(7, 9, 3, 1, 13, 12, 11, 14, 2, 6, 5, 10, 4, 0, 15, 8);
    ROUND(9, 0, 5, 7, 2, 4, 10, 15, 14, 1, 11, 12, 6, 8, 3, 13);
    ROUND(2, 12, 6, 10, 0, 11, 8, 3, 4, 13, 7, 5, 15, 14, 1, 9);
    ROUND(12, 5, 1, 15, 14, 13, 4, 10, 0, 7, 6, 3, 9, 2, 8, 11);
    ROUND(13, 11, 7, 14, 12, 1, 3, 9, 5, 0, 15, 4, 8, 6, 2, 10);
    ROUND(6, 15, 14, 9, 11, 3, 0, 8, 12, 2, 13, 7, 1, 4, 10, 5);
    ROUND(10, 2, 8, 4, 7, 6, 1, 5, 15, 11, 9, 14, 3, 12, 13, 0);
    ROUND(0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15);
    ROUND(14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3);
#pragma unroll
    for (int i = 0; i < 8; i++) h[i] ^= v[i] ^ v[i + 8];
}

__device__ __forceinline__ void init256(u64 h[8]) {
#pragma unroll
    for (int i = 0; i < 8; i++) h[i] = IV[i];
    h[0] ^= 0x01010020ULL;
}

// element(j) = last 31 bytes of H(BE32(j) || BE32(h) || M); M = BE64(0..1023). 8200 bytes = 65 blocks.
__device__ Elem element(u32 j, u32 height) {
    u64 h[8], m[16];
    init256(h);
    m[0] = bswap64(((u64)j << 32) | height);
#pragma unroll
    for (int t = 1; t < 16; t++) m[t] = bswap64((u64)(t - 1));
    compress(h, m, 128, 0);
    for (u32 k = 1; k < 64; k++) {
        u64 base = 16ULL * k - 1ULL;
#pragma unroll
        for (int t = 0; t < 16; t++) m[t] = bswap64(base + t);
        compress(h, m, 128ULL * (k + 1), 0);
    }
    m[0] = bswap64(1023ULL);
#pragma unroll
    for (int t = 1; t < 16; t++) m[t] = 0;
    compress(h, m, 8200, 1);
    Elem e;
    e.s0 = bswap64(h[3]);
    e.s1 = bswap64(h[2]);
    e.s2 = bswap64(h[1]);
    e.s3 = bswap64(h[0]) & 0x00FFFFFFFFFFFFFFULL;
    return e;
}

extern "C" __global__ void gen_table(Elem* out, u32 start, u32 count, u32 height) {
    u32 gid = blockIdx.x * blockDim.x + threadIdx.x;
    if (gid >= count) return;
    out[start + gid] = element(start + gid, height);
}

// Returns the 256-bit hit as big-endian limbs (r[0] most significant).
__device__ void autolykos_hit(const Elem* __restrict__ table, u32 n, u64 mw0, u64 mw1, u64 mw2, u64 mw3,
                              u64 nonce, u64 r[4]) {
    u64 h[8], m[16];
    u64 nonce_le = bswap64(nonce);

    // i = BE64(last 8 bytes of H(msg || nonce)) mod N
    init256(h);
    m[0] = mw0; m[1] = mw1; m[2] = mw2; m[3] = mw3; m[4] = nonce_le;
#pragma unroll
    for (int t = 5; t < 16; t++) m[t] = 0;
    compress(h, m, 40, 1);
    u32 i = (u32)(bswap64(h[3]) % (u64)n);
    Elem f = table[i];

    // seed = BE256(f)[1..32] || msg || nonce (71 bytes), assembled as shifted 64-bit words.
    u64 xw[10] = {bswap64(f.s3), bswap64(f.s2), bswap64(f.s1), bswap64(f.s0), mw0, mw1, mw2, mw3, nonce_le, 0};
#pragma unroll
    for (int w = 0; w < 9; w++) m[w] = (xw[w] >> 8) | (xw[w + 1] << 56);
#pragma unroll
    for (int t = 9; t < 16; t++) m[t] = 0;
    init256(h);
    compress(h, m, 71, 1);

    // 32 indexes: BE32 windows of digest || digest[0..3]
    u64 ew[5] = {h[0], h[1], h[2], h[3], h[0]};
    u64 s0 = 0, s1 = 0, s2 = 0, s3 = 0;
#pragma unroll
    for (int t = 0; t < 32; t++) {
        int w = t >> 3, sh = (t & 7) * 8;
        u64 win = sh ? ((ew[w] >> sh) | (ew[w + 1] << (64 - sh))) : ew[w];
        u32 idx = bswap32((u32)win) % n;
        Elem e = table[idx];
        // 256-bit add. Each element is < 2^248 and the sum is < 2^253, so s3 never overflows.
        u64 a = s0 + e.s0; u64 c0 = a < s0; s0 = a;
        u64 b = s1 + e.s1; u64 c1 = b < s1; b += c0; c1 += b < c0; s1 = b;
        u64 c = s2 + e.s2; u64 c2 = c < s2; c += c1; c2 += c < c1; s2 = c;
        s3 = s3 + e.s3 + c2;
    }

    init256(h);
    m[0] = bswap64(s3); m[1] = bswap64(s2); m[2] = bswap64(s1); m[3] = bswap64(s0);
#pragma unroll
    for (int t = 4; t < 16; t++) m[t] = 0;
    compress(h, m, 32, 1);
    r[0] = bswap64(h[0]); r[1] = bswap64(h[1]); r[2] = bswap64(h[2]); r[3] = bswap64(h[3]);
}

__device__ __forceinline__ int below(const u64 x[4], u64 t0, u64 t1, u64 t2, u64 t3) {
    if (x[0] != t0) return x[0] < t0;
    if (x[1] != t1) return x[1] < t1;
    if (x[2] != t2) return x[2] < t2;
    return x[3] < t3;
}

// Scans nonces [nonce_base, nonce_base + grid size) and records those with hit < target.
extern "C" __global__ void search(const Elem* __restrict__ table, u32 n, u64 mw0, u64 mw1, u64 mw2, u64 mw3,
                                  u64 nonce_base, u64 t0, u64 t1, u64 t2, u64 t3,
                                  u32* out_count, u64* out_nonces, u32 max_out) {
    u64 nonce = nonce_base + (u64)blockIdx.x * blockDim.x + threadIdx.x;
    u64 r[4];
    autolykos_hit(table, n, mw0, mw1, mw2, mw3, nonce, r);
    if (below(r, t0, t1, t2, t3)) {
        u32 slot = atomicAdd(out_count, 1u);
        if (slot < max_out) out_nonces[slot] = nonce;
    }
}

// Writes the hit (4 big-endian limbs) for each nonce in [nonce_base, nonce_base + count); for self-tests.
extern "C" __global__ void hits(const Elem* __restrict__ table, u32 n, u64 mw0, u64 mw1, u64 mw2, u64 mw3,
                                u64 nonce_base, u32 count, u64* out) {
    u32 gid = blockIdx.x * blockDim.x + threadIdx.x;
    if (gid >= count) return;
    u64 r[4];
    autolykos_hit(table, n, mw0, mw1, mw2, mw3, nonce_base + gid, r);
    out[4 * gid + 0] = r[0];
    out[4 * gid + 1] = r[1];
    out[4 * gid + 2] = r[2];
    out[4 * gid + 3] = r[3];
}
