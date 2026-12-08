// ProofMint GPU kernels: Autolykos v2 (Ergo) table generation and nonce search.
//
// Bit-exact with reference/autolykos2.py and contracts/src/lib/Autolykos2.sol.
//
// Table layout: element j is stored as a ulong4 of little-endian 64-bit limbs (s0 least
// significant) of the 248-bit value last31(H(BE32(j) || BE32(h) || M)). The table is split into
// chunks of 2^CHUNK_LOG2 elements because OpenCL caps a single allocation (often 1/4 of VRAM).

#define CHUNK_LOG2 24
#define CHUNK_MASK ((1u << CHUNK_LOG2) - 1u)

#define ROTR64(x, n) rotate((x), (ulong)(64 - (n)))

inline ulong bswap64(ulong x) {
    return as_ulong(as_uchar8(x).s76543210);
}

inline uint bswap32(uint x) {
    return as_uint(as_uchar4(x).s3210);
}

__constant ulong IV[8] = {
    0x6a09e667f3bcc908UL, 0xbb67ae8584caa73bUL, 0x3c6ef372fe94f82bUL, 0xa54ff53a5f1d36f1UL,
    0x510e527fade682d1UL, 0x9b05688c2b3e6c1fUL, 0x1f83d9abfb41bd6bUL, 0x5be0cd19137e2179UL};

__constant uchar SIGMA[10][16] = {
    {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15},
    {14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3},
    {11, 8, 12, 0, 5, 2, 15, 13, 10, 14, 3, 6, 7, 1, 9, 4},
    {7, 9, 3, 1, 13, 12, 11, 14, 2, 6, 5, 10, 4, 0, 15, 8},
    {9, 0, 5, 7, 2, 4, 10, 15, 14, 1, 11, 12, 6, 8, 3, 13},
    {2, 12, 6, 10, 0, 11, 8, 3, 4, 13, 7, 5, 15, 14, 1, 9},
    {12, 5, 1, 15, 14, 13, 4, 10, 0, 7, 6, 3, 9, 2, 8, 11},
    {13, 11, 7, 14, 12, 1, 3, 9, 5, 0, 15, 4, 8, 6, 2, 10},
    {6, 15, 14, 9, 11, 3, 0, 8, 12, 2, 13, 7, 1, 4, 10, 5},
    {10, 2, 8, 4, 7, 6, 1, 5, 15, 11, 9, 14, 3, 12, 13, 0}};

#define G(a, b, c, d, x, y)              \
    a = a + b + (x); d = ROTR64(d ^ a, 32); \
    c = c + d;       b = ROTR64(b ^ c, 24); \
    a = a + b + (y); d = ROTR64(d ^ a, 16); \
    c = c + d;       b = ROTR64(b ^ c, 63);

// BLAKE2b compression. `t` is the byte counter (inputs here are < 2^64 bytes, so t_hi = 0).
inline void compress(ulong h[8], const ulong m[16], ulong t, int last) {
    ulong v[16];
#pragma unroll
    for (int i = 0; i < 8; i++) {
        v[i] = h[i];
        v[i + 8] = IV[i];
    }
    v[12] ^= t;
    if (last) v[14] = ~v[14];
#pragma unroll
    for (int r = 0; r < 12; r++) {
        G(v[0], v[4], v[8], v[12], m[SIGMA[r % 10][0]], m[SIGMA[r % 10][1]]);
        G(v[1], v[5], v[9], v[13], m[SIGMA[r % 10][2]], m[SIGMA[r % 10][3]]);
        G(v[2], v[6], v[10], v[14], m[SIGMA[r % 10][4]], m[SIGMA[r % 10][5]]);
        G(v[3], v[7], v[11], v[15], m[SIGMA[r % 10][6]], m[SIGMA[r % 10][7]]);
        G(v[0], v[5], v[10], v[15], m[SIGMA[r % 10][8]], m[SIGMA[r % 10][9]]);
        G(v[1], v[6], v[11], v[12], m[SIGMA[r % 10][10]], m[SIGMA[r % 10][11]]);
        G(v[2], v[7], v[8], v[13], m[SIGMA[r % 10][12]], m[SIGMA[r % 10][13]]);
        G(v[3], v[4], v[9], v[14], m[SIGMA[r % 10][14]], m[SIGMA[r % 10][15]]);
    }
#pragma unroll
    for (int i = 0; i < 8; i++) h[i] ^= v[i] ^ v[i + 8];
}

inline void init256(ulong h[8]) {
#pragma unroll
    for (int i = 0; i < 8; i++) h[i] = IV[i];
    h[0] ^= 0x01010020UL;
}

// element(j) = last 31 bytes of H(BE32(j) || BE32(h) || M); M = BE64(0..1023). 8200 bytes = 65 blocks.
inline ulong4 element(uint j, uint height) {
    ulong h[8], m[16];
    init256(h);
    m[0] = bswap64(((ulong)j << 32) | height);
#pragma unroll
    for (int t = 1; t < 16; t++) m[t] = bswap64((ulong)(t - 1));
    compress(h, m, 128, 0);
    for (uint k = 1; k < 64; k++) {
        ulong base = 16UL * k - 1UL;
#pragma unroll
        for (int t = 0; t < 16; t++) m[t] = bswap64(base + t);
        compress(h, m, 128UL * (k + 1), 0);
    }
    m[0] = bswap64(1023UL);
#pragma unroll
    for (int t = 1; t < 16; t++) m[t] = 0;
    compress(h, m, 8200, 1);
    return (ulong4)(bswap64(h[3]), bswap64(h[2]), bswap64(h[1]), bswap64(h[0]) & 0x00FFFFFFFFFFFFFFUL);
}

__kernel void gen_table(__global ulong4* out, uint out_offset, uint start, uint count, uint height) {
    uint gid = get_global_id(0);
    if (gid >= count) return;
    out[out_offset + gid] = element(start + gid, height);
}

inline ulong4 load_elem(uint idx, __global const ulong4* t0, __global const ulong4* t1,
                        __global const ulong4* t2, __global const ulong4* t3, __global const ulong4* t4,
                        __global const ulong4* t5, __global const ulong4* t6, __global const ulong4* t7) {
    uint o = idx & CHUNK_MASK;
    switch (idx >> CHUNK_LOG2) {
        case 0: return t0[o];
        case 1: return t1[o];
        case 2: return t2[o];
        case 3: return t3[o];
        case 4: return t4[o];
        case 5: return t5[o];
        case 6: return t6[o];
        default: return t7[o];
    }
}

#define TABLE_ARGS                                                                               \
    __global const ulong4 *t0, __global const ulong4 *t1, __global const ulong4 *t2,             \
        __global const ulong4 *t3, __global const ulong4 *t4, __global const ulong4 *t5,         \
        __global const ulong4 *t6, __global const ulong4 *t7
#define TABLES t0, t1, t2, t3, t4, t5, t6, t7

// Returns the 256-bit hit as big-endian limbs (s0 most significant).
inline ulong4 autolykos_hit(TABLE_ARGS, uint n, ulong4 msgw, ulong nonce) {
    ulong h[8], m[16];
    ulong nonce_le = bswap64(nonce);

    // i = BE64(last 8 bytes of H(msg || nonce)) mod N
    init256(h);
    m[0] = msgw.s0; m[1] = msgw.s1; m[2] = msgw.s2; m[3] = msgw.s3; m[4] = nonce_le;
#pragma unroll
    for (int t = 5; t < 16; t++) m[t] = 0;
    compress(h, m, 40, 1);
    uint i = (uint)(bswap64(h[3]) % (ulong)n);
    ulong4 f = load_elem(i, TABLES);

    // seed = BE256(f)[1..32] || msg || nonce (71 bytes). With X = BE256(f) || msg || nonce
    // (72 aligned bytes, words xw), the seed's word w is (xw[w] >> 8) | (xw[w+1] << 56).
    ulong xw[10] = {bswap64(f.s3), bswap64(f.s2), bswap64(f.s1), bswap64(f.s0),
                    msgw.s0, msgw.s1, msgw.s2, msgw.s3, nonce_le, 0};
#pragma unroll
    for (int w = 0; w < 9; w++) m[w] = (xw[w] >> 8) | (xw[w + 1] << 56);
#pragma unroll
    for (int t = 9; t < 16; t++) m[t] = 0;
    init256(h);
    compress(h, m, 71, 1);

    // 32 indexes: BE32 windows of digest || digest[0..3]
    ulong ew[5] = {h[0], h[1], h[2], h[3], h[0]};
    ulong s0 = 0, s1 = 0, s2 = 0, s3 = 0;
#pragma unroll
    for (int t = 0; t < 32; t++) {
        int w = t >> 3, sh = (t & 7) * 8;
        ulong win = sh ? ((ew[w] >> sh) | (ew[w + 1] << (64 - sh))) : ew[w];
        uint idx = bswap32((uint)win) % n;
        ulong4 e = load_elem(idx, TABLES);
        // 256-bit add. Each element is < 2^248 and the sum is < 2^253, so s3 never overflows.
        ulong a = s0 + e.s0; ulong c0 = a < s0; s0 = a;
        ulong b = s1 + e.s1; ulong c1 = b < s1; b += c0; c1 += b < c0; s1 = b;
        ulong c = s2 + e.s2; ulong c2 = c < s2; c += c1; c2 += c < c1; s2 = c;
        s3 = s3 + e.s3 + c2;
    }

    init256(h);
    m[0] = bswap64(s3); m[1] = bswap64(s2); m[2] = bswap64(s1); m[3] = bswap64(s0);
#pragma unroll
    for (int t = 4; t < 16; t++) m[t] = 0;
    compress(h, m, 32, 1);
    return (ulong4)(bswap64(h[0]), bswap64(h[1]), bswap64(h[2]), bswap64(h[3]));
}

inline int below(ulong4 x, ulong4 y) {
    if (x.s0 != y.s0) return x.s0 < y.s0;
    if (x.s1 != y.s1) return x.s1 < y.s1;
    if (x.s2 != y.s2) return x.s2 < y.s2;
    return x.s3 < y.s3;
}

// Scans nonces [nonce_base, nonce_base + global size) and records those with hit < target.
__kernel void search(TABLE_ARGS, uint n, ulong4 msgw, ulong nonce_base, ulong4 target,
                     __global uint* out_count, __global ulong* out_nonces, uint max_out) {
    ulong nonce = nonce_base + get_global_id(0);
    ulong4 hv = autolykos_hit(TABLES, n, msgw, nonce);
    if (below(hv, target)) {
        uint slot = atomic_inc(out_count);
        if (slot < max_out) out_nonces[slot] = nonce;
    }
}

// Writes the hit for each nonce in [nonce_base, nonce_base + global size); used by self-tests.
__kernel void hits(TABLE_ARGS, uint n, ulong4 msgw, ulong nonce_base, __global ulong4* out) {
    uint gid = get_global_id(0);
    out[gid] = autolykos_hit(TABLES, n, msgw, nonce_base + gid);
}
