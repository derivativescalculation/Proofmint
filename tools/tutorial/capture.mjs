// Captures the real site pages used in the tutorial video, with the positions of the elements the camera
// zooms to. Usage: node tools/tutorial/capture.mjs <site-url> <out-dir> [miner-address]
// puppeteer-core is resolved through NODE_PATH (wallet/node_modules) and Chrome/Edge from CHROME or the usual paths.
import { createRequire } from "node:module";
import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const require = createRequire(import.meta.url);
const puppeteer = (await import(pathToFileURL(require.resolve("puppeteer-core")).href)).default;
const [site, out, minerAddr] = process.argv.slice(2);
mkdirSync(out, { recursive: true });
const chrome = [process.env.CHROME, "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"].find((p) => p && existsSync(p));

const browser = await puppeteer.launch({ executablePath: chrome, headless: true, args: ["--no-sandbox", "--hide-scrollbars"] });
const page = await browser.newPage();
const rects = {};
async function shot(name, route, sel, { w = 1440, h = 900, full = true } = {}) {
  await page.setViewport({ width: w, height: h, deviceScaleFactor: 2 });
  await page.goto(`${site}/#/${route}`, { waitUntil: "networkidle0" });
  await new Promise((r) => setTimeout(r, 1200));
  rects[name] = await page.evaluate((sel) => {
    const out = { page: { w: document.documentElement.scrollWidth, h: document.documentElement.scrollHeight } };
    for (const [k, q] of Object.entries(sel)) {
      const el = document.querySelector(q);
      if (el) { const r = el.getBoundingClientRect(); out[k] = { x: r.x + scrollX, y: r.y + scrollY, w: r.width, h: r.height }; }
    }
    return out;
  }, sel);
  await page.screenshot({ path: path.join(out, `${name}.png`), fullPage: full });
}
await shot("mine", "mine", {
  download: ".dl-card .btn.primary", card: ".dl-card", cmd: ".cmd", video: ".video-card", steps: ".steps3", sha: ".sha",
});
if (minerAddr) {
  await shot("dashboard", `miner/${minerAddr}`, { cards: ".mcards", status: ".mgrid > section:first-child", chart: ".mchart", activity: "main section.mt" });
}
writeFileSync(path.join(out, "rects.json"), JSON.stringify(rects, null, 2));
await browser.close();
console.log(JSON.stringify(rects));
