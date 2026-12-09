// Renders the setup walkthrough video from a scene script (see build_script.py) with headless Chrome and ffmpeg.
//   node tools/tutorial/render.mjs <script.json> <out.mp4> [--fps 30] [--poster out.jpg@seconds]
// puppeteer-core comes from NODE_PATH (wallet/node_modules); ffmpeg must be on PATH.
import { createRequire } from "node:module";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const require = createRequire(import.meta.url);
const puppeteer = (await import(pathToFileURL(require.resolve("puppeteer-core")).href)).default;
const here = path.dirname(fileURLToPath(import.meta.url));
const [scriptPath, out, ...rest] = process.argv.slice(2);
const opt = (k, d) => { const i = rest.indexOf(k); return i >= 0 ? rest[i + 1] : d; };
const fps = Number(opt("--fps", 30));
const poster = opt("--poster", null);
const script = JSON.parse(readFileSync(scriptPath, "utf8"));
const chrome = [process.env.CHROME, "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"].find((p) => p && existsSync(p));

const browser = await puppeteer.launch({ executablePath: chrome, headless: true,
  args: ["--no-sandbox", "--allow-file-access-from-files", "--hide-scrollbars", "--force-color-profile=srgb"] });
const page = await browser.newPage();
await page.setViewport({ width: 1920, height: 1080, deviceScaleFactor: 1 });
await page.goto(pathToFileURL(path.join(here, "stage.html")).href);
await page.evaluate((s) => window.setup(s), script);

const ff = spawn("ffmpeg", ["-y", "-loglevel", "error", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", String(fps), "-i", "-",
  "-c:v", "libx264", "-preset", "slow", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-r", String(fps), out],
  { stdio: ["pipe", "inherit", "inherit"] });
const write = (buf) => new Promise((res) => (ff.stdin.write(buf) ? res() : ff.stdin.once("drain", res)));
const total = Math.round(script.duration * fps);
const t0 = Date.now();
for (let f = 0; f < total; f++) {
  const t = f / fps;
  await page.evaluate((t) => window.frame(t), t);
  const jpg = await page.screenshot({ type: "jpeg", quality: 92, optimizeForSpeed: true });
  await write(jpg);
  if (poster && Math.abs(t - Number(poster.split("@")[1])) < 0.5 / fps) writeFileSync(poster.split("@")[0], jpg);
  if (f % (fps * 5) === 0) console.log(`frame ${f}/${total} (${((Date.now() - t0) / 1000).toFixed(0)} s)`);
}
ff.stdin.end();
await new Promise((res, rej) => ff.on("close", (c) => (c === 0 ? res() : rej(new Error(`ffmpeg exited ${c}`)))));
await browser.close();
console.log(`wrote ${out} (${total} frames)`);
