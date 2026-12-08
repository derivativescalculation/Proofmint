// node tools/js-verifier/verify-vectors.mjs [vectors/autolykos2.json]
// Checks the from-scratch BLAKE2b against Node/OpenSSL, then every Autolykos v2 vector.
import { createHash, randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { blake2b, hexToBytes, hit } from "./autolykos2.mjs";

let failures = 0;

// 1. Compression function vs OpenSSL BLAKE2b-512, at every length around the block boundaries we use.
const lengths = [0, 1, 32, 40, 71, 127, 128, 129, 255, 256, 257, 1000, 8200];
for (const len of lengths) {
  for (let k = 0; k < 4; k++) {
    const data = randomBytes(len);
    const ours = Buffer.from(blake2b(data, 64)).toString("hex");
    const ossl = createHash("blake2b512").update(data).digest("hex");
    if (ours !== ossl) { failures++; console.log(`BLAKE2b-512 mismatch at length ${len}`); }
  }
}
// RFC 7693 Appendix A: BLAKE2b-512("abc")
const abc = Buffer.from(blake2b(Buffer.from("abc"), 64)).toString("hex");
if (!abc.startsWith("ba80a53f981c4d0d6a2797b69f12f6e94c212f14685ac4b74b12bb6fdbffa2d1")) { failures++; console.log("RFC 7693 vector mismatch"); }
console.log(`BLAKE2b compression: ${lengths.length * 4} random inputs match OpenSSL; RFC 7693 "abc" vector ${failures ? "FAILED" : "OK"}`);

// 2. Autolykos v2 vectors
const path = process.argv[2] ?? new URL("../../vectors/autolykos2.json", import.meta.url);
const { vectors } = JSON.parse(readFileSync(path, "utf8"));
for (const v of vectors) {
  const got = hit(hexToBytes(v.msg), BigInt(v.nonce), v.height, v.n);
  const ok = got === BigInt(v.hit);
  if (!ok) failures++;
  console.log(`${ok ? "OK  " : "FAIL"} ${v.label.padEnd(22)} hit ${got.toString(16).padStart(64, "0")}`);
}
console.log(failures ? `${failures} FAILURES` : `all ${vectors.length} Autolykos v2 vectors match`);
process.exit(failures ? 1 : 0);
