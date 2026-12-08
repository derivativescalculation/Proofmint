// Design review screenshots: pages at desktop and phone width, plus the wallet modal views.
//   node test/shots.mjs <site-url> <out-dir>
import puppeteer, { KnownDevices } from "puppeteer-core";

const [site, out] = [process.argv[2], process.argv[3]];
const browser = await puppeteer.launch({ executablePath: process.env.CHROME || "C:/Program Files/Google/Chrome/Application/chrome.exe", headless: true });
const shot = async (page, name) => page.screenshot({ path: `${out}/${name}.png`, fullPage: true });
try {
  for (const [tag, setup] of [["d", (p) => p.setViewport({ width: 1366, height: 900 })], ["m", (p) => p.emulate(KnownDevices["Pixel 5"])]]) {
    const ctx = await browser.createBrowserContext();
    const page = await ctx.newPage();
    await setup(page);
    for (const route of ["", "trade", "mine"]) {
      await page.goto(`${site}/?t=${Date.now()}#/${route}`, { waitUntil: "networkidle2" });
      await new Promise((r) => setTimeout(r, 1200));
      await shot(page, `r_${tag}_${route || "overview"}`);
    }
    await page.click("#wallet-root .wm-trigger");
    await page.waitForSelector(".wm-sheet");
    await new Promise((r) => setTimeout(r, 400));
    await page.screenshot({ path: `${out}/r_${tag}_modal.png` });
    if (tag === "d") {
      for (const r of await page.$$(".wm-row")) if ((await r.evaluate((e) => e.innerText)).includes("Trust")) { await r.click(); break; }
      await page.waitForSelector(".wm-qr svg");
      await new Promise((r) => setTimeout(r, 300));
      await page.screenshot({ path: `${out}/r_d_modal_qr.png` });
    }
    await ctx.close();
  }
} finally {
  await browser.close();
}
console.log("ok");
