// Independent Autolykos v2 implementation in JavaScript, written from RFC 7693 (BLAKE2b) and the
// Ergo specification. It shares no code with the Python reference, the Solidity verifier or the
// OpenCL kernel, so agreement on the shared vectors is real cross-implementation evidence.

const MASK = (1n << 64n) - 1n;
const IV = [
  0x6a09e667f3bcc908n, 0xbb67ae8584caa73bn, 0x3c6ef372fe94f82bn, 0xa54ff53a5f1d36f1n,
  0x510e527fade682d1n, 0x9b05688c2b3e6c1fn, 0x1f83d9abfb41bd6bn, 0x5be0cd19137e2179n,
];
const SIGMA = [
  [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15],
  [14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3],
  [11, 8, 12, 0, 5, 2, 15, 13, 10, 14, 3, 6, 7, 1, 9, 4],
  [7, 9, 3, 1, 13, 12, 11, 14, 2, 6, 5, 10, 4, 0, 15, 8],
  [9, 0, 5, 7, 2, 4, 10, 15, 14, 1, 11, 12, 6, 8, 3, 13],
  [2, 12, 6, 10, 0, 11, 8, 3, 4, 13, 7, 5, 15, 14, 1, 9],
  [12, 5, 1, 15, 14, 13, 4, 10, 0, 7, 6, 3, 9, 2, 8, 11],
  [13, 11, 7, 14, 12, 1, 3, 9, 5, 0, 15, 4, 8, 6, 2, 10],
  [6, 15, 14, 9, 11, 3, 0, 8, 12, 2, 13, 7, 1, 4, 10, 5],
  [10, 2, 8, 4, 7, 6, 1, 5, 15, 11, 9, 14, 3, 12, 13, 0],
];

const rotr = (x, n) => ((x >> n) | (x << (64n - n))) & MASK;

function compress(h, block, t, last) {
  const m = new Array(16);
  for (let i = 0; i < 16; i++) {
    let w = 0n;
    for (let b = 7; b >= 0; b--) w = (w << 8n) | BigInt(block[i * 8 + b]);
    m[i] = w;
  }
  const v = [...h, ...IV];
  v[12] ^= t & MASK;
  v[13] ^= t >> 64n;
  if (last) v[14] ^= MASK;
  const G = (a, b, c, d, x, y) => {
    v[a] = (v[a] + v[b] + x) & MASK; v[d] = rotr(v[d] ^ v[a], 32n);
    v[c] = (v[c] + v[d]) & MASK;     v[b] = rotr(v[b] ^ v[c], 24n);
    v[a] = (v[a] + v[b] + y) & MASK; v[d] = rotr(v[d] ^ v[a], 16n);
    v[c] = (v[c] + v[d]) & MASK;     v[b] = rotr(v[b] ^ v[c], 63n);
  };
  for (let r = 0; r < 12; r++) {
    const s = SIGMA[r % 10];
    G(0, 4, 8, 12, m[s[0]], m[s[1]]);
    G(1, 5, 9, 13, m[s[2]], m[s[3]]);
    G(2, 6, 10, 14, m[s[4]], m[s[5]]);
    G(3, 7, 11, 15, m[s[6]], m[s[7]]);
    G(0, 5, 10, 15, m[s[8]], m[s[9]]);
    G(1, 6, 11, 12, m[s[10]], m[s[11]]);
    G(2, 7, 8, 13, m[s[12]], m[s[13]]);
    G(3, 4, 9, 14, m[s[14]], m[s[15]]);
  }
  for (let i = 0; i < 8; i++) h[i] ^= v[i] ^ v[i + 8];
}

/** Unkeyed BLAKE2b with an `outLen`-byte digest (RFC 7693). */
export function blake2b(data, outLen = 32) {
  const h = [...IV];
  h[0] ^= 0x01010000n ^ BigInt(outLen);
  const n = data.length;
  let off = 0;
  // Every full block except the last is compressed as non-final; an empty input is one zero block.
  while (n - off > 128) {
    compress(h, data.subarray(off, off + 128), BigInt(off + 128), false);
    off += 128;
  }
  const lastBlock = new Uint8Array(128);
  lastBlock.set(data.subarray(off));
  compress(h, lastBlock, BigInt(n), true);
  const out = new Uint8Array(outLen);
  for (let i = 0; i < outLen; i++) out[i] = Number((h[i >> 3] >> BigInt(8 * (i & 7))) & 0xffn);
  return out;
}

const beBytes = (x, len) => {
  const out = new Uint8Array(len);
  for (let i = len - 1; i >= 0; i--) { out[i] = Number(x & 0xffn); x >>= 8n; }
  return out;
};
const toBig = (bytes) => bytes.reduce((acc, b) => (acc << 8n) | BigInt(b), 0n);
const concat = (...parts) => {
  const out = new Uint8Array(parts.reduce((s, p) => s + p.length, 0));
  let o = 0;
  for (const p of parts) { out.set(p, o); o += p.length; }
  return out;
};

const M = concat(...Array.from({ length: 1024 }, (_, i) => beBytes(BigInt(i), 8)));

function element(j, heightBytes) {
  return toBig(blake2b(concat(beBytes(BigInt(j), 4), heightBytes, M)).subarray(1));
}

/** Autolykos v2 hit for a 32-byte message, BigInt nonce (8 bytes BE), height and table size. */
export function hit(msg, nonce, height, n) {
  const nonceBytes = beBytes(nonce, 8);
  const hBytes = beBytes(BigInt(height), 4);
  const N = BigInt(n);
  const i = toBig(blake2b(concat(msg, nonceBytes)).subarray(24)) % N;
  const f = beBytes(element(i, hBytes), 31);
  const seed = blake2b(concat(f, msg, nonceBytes));
  const ext = concat(seed, seed.subarray(0, 3));
  let sum = 0n;
  for (let t = 0; t < 32; t++) sum += element(toBig(ext.subarray(t, t + 4)) % N, hBytes);
  return toBig(blake2b(beBytes(sum, 32)));
}

export const hexToBytes = (hex) => Uint8Array.from(hex.replace(/^0x/, "").match(/../g).map((b) => parseInt(b, 16)));
