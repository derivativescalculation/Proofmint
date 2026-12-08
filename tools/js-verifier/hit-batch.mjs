// Reads JSON lines {"msg": "0x..", "nonce": "123", "height": 1, "n": 67108864} from stdin and
// writes one hit (0x-prefixed, 64 hex chars) per line using the independent JS implementation.
import { createInterface } from "node:readline";
import { hexToBytes, hit } from "./autolykos2.mjs";

const rl = createInterface({ input: process.stdin });
for await (const line of rl) {
  if (!line.trim()) continue;
  const q = JSON.parse(line);
  const h = hit(hexToBytes(q.msg), BigInt(q.nonce), q.height, q.n);
  process.stdout.write("0x" + h.toString(16).padStart(64, "0") + "\n");
}
