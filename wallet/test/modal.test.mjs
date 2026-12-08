// Wallet modal checks on the running site (puppeteer + the installed Chrome).
//   node test/modal.test.mjs https://proofmint-web-production.up.railway.app/
import puppeteer, { KnownDevices } from "puppeteer-core";

const SITE = process.argv[2] || "http://127.0.0.1:18095/";
const CHROME = process.env.CHROME || "C:/Program Files/Google/Chrome/Application/chrome.exe";
const results = [];
const pageErrors = [];
const ok = (name, cond, detail = "") => {
  results.push({ name, pass: !!cond });
  console.log(`${cond ? "PASS" : "FAIL"} ${name}${detail ? `  (${detail})` : ""}`);
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// A minimal EIP-1193 wallet. `chainHex` is what it reports; `rejectSwitch` makes chain switching fail like a user "Reject".
const fakeWallet = ({ flags = {}, eip6963 = null, chainHex = "0x38", rejectSwitch = false } = {}) => `(() => {
  const account = "0x1111222233334444555566667777888899990000";
  const listeners = {};
  let authorized = false; // like a real wallet: no accounts until the user approves
  const provider = Object.assign({
    on(e, f) { (listeners[e] ||= []).push(f); }, removeListener(e, f) { listeners[e] = (listeners[e] || []).filter((x) => x !== f); },
    async request({ method }) {
      window.__walletCalls = (window.__walletCalls || []).concat(method);
      switch (method) {
        case "eth_requestAccounts": authorized = true; return [account];
        case "eth_accounts": return authorized ? [account] : [];
        case "eth_chainId": return "${chainHex}";
        case "net_version": return String(parseInt("${chainHex}", 16));
        case "wallet_requestPermissions": authorized = true; return [{ parentCapability: "eth_accounts", caveats: [{ type: "restrictReturnedAccounts", value: [account] }] }];
        case "wallet_switchEthereumChain": ${rejectSwitch ? 'throw Object.assign(new Error("User rejected the request."), { code: 4001 });' : "return null;"}
        case "eth_getBalance": return "0xde0b6b3a7640000";
        case "eth_blockNumber": return "0x1";
        default: throw Object.assign(new Error("unsupported " + method), { code: 4200 });
      }
    },
  }, ${JSON.stringify(flags)});
  ${eip6963 ? `const info = ${JSON.stringify(eip6963)};
  const announce = () => window.dispatchEvent(new CustomEvent("eip6963:announceProvider", { detail: Object.freeze({ info, provider }) }));
  window.addEventListener("eip6963:requestProvider", announce);
  announce();` : "window.ethereum = provider;"}
})();`;

const MM_ICON = "data:image/svg+xml;base64," + Buffer.from('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40"><rect width="40" height="40" rx="10" fill="#F6851B"/></svg>').toString("base64");

async function openPage(browser, label, { device, inject } = {}) {
  const ctx = await browser.createBrowserContext();
  await ctx.overridePermissions(new URL(SITE).origin, ["clipboard-read", "clipboard-write", "clipboard-sanitized-write"]);
  const page = await ctx.newPage();
  if (device) await page.emulate(device);
  else await page.setViewport({ width: 1280, height: 860 });
  page.on("pageerror", (e) => pageErrors.push(`[${label}] ${e.message}`));
  page.on("console", (m) => m.type() === "error" && pageErrors.push(`[${label}] console: ${m.text()}`));
  if (inject) await page.evaluateOnNewDocument(inject);
  await page.goto(SITE, { waitUntil: "networkidle2", timeout: 60000 });
  await page.waitForSelector("#wallet-root .wm-trigger:not([aria-hidden])", { timeout: 30000 });
  return { ctx, page };
}
const openModal = async (page) => {
  await page.click("#wallet-root .wm-trigger");
  await page.waitForSelector(".wm-sheet");
};
const text = (page, sel) => page.$eval(sel, (e) => e.innerText).catch(() => "");
const rowFor = async (page, name) => {
  for (const r of await page.$$(".wm-row")) if ((await r.evaluate((e) => e.innerText)).includes(name)) return r;
  return null;
};
const back = (page) => page.click('.wm-head button[aria-label="Back"]');

const browser = await puppeteer.launch({ executablePath: CHROME, headless: true, args: ["--no-sandbox"] });
const url = SITE;
try {
  // 1. Desktop, no wallet: QR and steps views
  {
    const { ctx, page } = await openPage(browser, "desktop");
    await openModal(page);
    const body = await text(page, ".wm-body");
    ok("desktop: no wallet detected, nothing listed under On this device", !body.includes("On this device") && !body.includes("Detected"));
    ok("desktop: hint and install links", body.includes("No browser wallet found. Scan with your phone instead.")
      && !!(await page.$('.wm-hint a[href^="https://metamask.io"]')) && !!(await page.$('.wm-hint a[href^="https://web3.okx.com"]')));
    ok("desktop: section label", body.toUpperCase().includes("USE A PHONE WALLET"));
    const qrTags = await page.$$eval(".wm-row", (rs) => rs.filter((r) => r.querySelector(".wm-tag")?.innerText === "QR").map((r) => r.querySelector(".wm-name").innerText));
    ok("desktop: QR tag on Trust, MetaMask, OKX only", JSON.stringify(qrTags) === JSON.stringify(["Trust Wallet", "MetaMask", "OKX Wallet"]), qrTags.join(", "));
    const expect = {
      "Trust Wallet": `https://link.trustwallet.com/open_url?coin_id=20000714&url=${encodeURIComponent(url)}`,
      MetaMask: `https://link.metamask.io/dapp/${url.replace(/^https:\/\//, "")}`,
      "OKX Wallet": `https://web3.okx.com/download?deeplink=${encodeURIComponent(`okx://wallet/dapp/url?dappUrl=${encodeURIComponent(url)}`)}`,
    };
    for (const [name, link] of Object.entries(expect)) {
      await (await rowFor(page, name)).click();
      await page.waitForSelector(".wm-qr .wm-qr-code svg");
      const got = await page.$eval(".wm-qr", (e) => e.dataset.link);
      const lead = await text(page, ".wm-lead");
      ok(`desktop: ${name} QR view encodes the deep link`, got === link && lead === `Scan with your phone camera. It opens this page inside ${name}, ready to connect.`, got.slice(0, 70));
      await back(page);
      await page.waitForSelector(".wm-row");
    }
    for (const [name, step] of [["Binance Wallet", "Open the Binance app → Wallet (Web3) → Browser, then paste the link."],
      ["Bitget Wallet", "Open Bitget Wallet → Discover, then paste the link in the search bar."], ["SafePal", "Open SafePal → Browser, then paste the link."], ["TokenPocket", null]]) {
      await (await rowFor(page, name)).click();
      await page.waitForSelector(".wm-steps");
      const steps = await page.$$eval(".wm-steps li", (ls) => ls.map((l) => l.innerText));
      ok(`desktop: ${name} steps view`, steps.length === 3 && steps[0] === "Copy the link below." && (!step || steps[1] === step) && steps[2] === "Tap Connect on the page that opens.");
      if (name === "Binance Wallet") {
        ok("desktop: steps view shows the page URL", (await text(page, ".wm-copy code")) === url);
        await page.click(".wm-copy button");
        await sleep(150);
        const clip = await page.evaluate(() => navigator.clipboard.readText().catch(() => ""));
        ok("desktop: Copy gives Copied feedback and copies the URL", (await text(page, ".wm-copy button")) === "Copied" && clip === url);
      }
      await back(page);
      await page.waitForSelector(".wm-row");
    }
    ok("desktop: body scroll locked while open", (await page.evaluate(() => document.body.style.overflow)) === "hidden");
    ok("desktop: rendered in a portal on <body>", await page.$eval(".wm-overlay", (e) => e.parentElement === document.body));
    ok("desktop: dialog semantics", await page.$eval(".wm-sheet", (e) => e.getAttribute("role") === "dialog" && e.getAttribute("aria-modal") === "true"));
    await page.keyboard.press("Escape");
    await sleep(100);
    ok("desktop: Escape closes, scroll restored", !(await page.$(".wm-sheet")) && (await page.evaluate(() => document.body.style.overflow)) !== "hidden");
    await openModal(page);
    await page.mouse.click(10, 10);
    await sleep(100);
    ok("desktop: click outside closes", !(await page.$(".wm-sheet")));
    await ctx.close();
  }

  // 2. Phone (Pixel 5), no wallet: deep-link hrefs
  {
    const { ctx, page } = await openPage(browser, "pixel5", { device: KnownDevices["Pixel 5"] });
    await openModal(page);
    const body = await text(page, ".wm-body");
    ok("phone: section label", body.toUpperCase().includes("OPEN IN YOUR WALLET APP"));
    const hrefs = await page.$$eval("a.wm-row", (as) => Object.fromEntries(as.map((a) => [a.querySelector(".wm-name").innerText, a.getAttribute("href")])));
    ok("phone: Trust is a direct link", hrefs["Trust Wallet"] === `https://link.trustwallet.com/open_url?coin_id=20000714&url=${encodeURIComponent(url)}`);
    ok("phone: MetaMask is a direct link", hrefs.MetaMask === `https://link.metamask.io/dapp/${url.replace(/^https:\/\//, "")}`);
    ok("phone: OKX is a direct link", hrefs["OKX Wallet"]?.startsWith("https://web3.okx.com/download?deeplink=okx%3A%2F%2Fwallet%2Fdapp%2Furl%3FdappUrl%3D"));
    ok("phone: TokenPocket is a tpdapp:// link", hrefs.TokenPocket === `tpdapp://open?params=${encodeURIComponent(JSON.stringify({ url, chain: "BSC", source: "ProofMint" }))}`);
    ok("phone: Binance, Bitget, SafePal are copy-link steps (no link)", !hrefs["Binance Wallet"] && !hrefs["Bitget Wallet"] && !hrefs.SafePal);
    ok("phone: no QR tags on mobile", !(await page.$$eval(".wm-tag", (t) => t.some((x) => x.innerText === "QR"))));
    await sleep(400); // let the 180 ms entry animation finish
    const sheet = await page.$eval(".wm-sheet", (e) => ({ w: e.getBoundingClientRect().width, bottom: Math.round(e.getBoundingClientRect().bottom), vw: innerWidth, vh: innerHeight }));
    ok("phone: bottom sheet, full width", sheet.w === sheet.vw && Math.abs(sheet.bottom - sheet.vh) <= 1, JSON.stringify(sheet));
    await ctx.close();
  }

  // 3. Injected provider with isTrust and no EIP-6963
  {
    const { ctx, page } = await openPage(browser, "trust-injected", { inject: fakeWallet({ flags: { isTrust: true, isMetaMask: true } }) });
    await openModal(page);
    const row = await rowFor(page, "Trust Wallet");
    const rowText = row ? await row.evaluate((e) => e.innerText.replace(/\s+/g, " ")) : "";
    ok("trust: listed as Trust Wallet · Detected (flags checked before isMetaMask)", rowText.includes("Trust Wallet") && /detected/i.test(rowText), rowText);
    ok("trust: only one detected row, no SDK connectors", (await page.$$eval(".wm-section", (s) => s[0].querySelectorAll(".wm-row").length)) === 1);
    await row.click();
    await page.waitForSelector(".wm-connected", { timeout: 15000 }).catch(() => {});
    ok("trust: connects; modal closes; header shows the account", !(await page.$(".wm-sheet")) && (await text(page, ".wm-connected")).includes("0x11…0000"));
    await ctx.close();
  }

  // 4. EIP-6963 announcement as MetaMask
  {
    const info = { uuid: "5f1c2c2e-7a52-4a6b-9a6e-1d8e0c1b2a3f", name: "MetaMask", icon: MM_ICON, rdns: "io.metamask" };
    const { ctx, page } = await openPage(browser, "eip6963", { inject: fakeWallet({ eip6963: info, flags: { isMetaMask: true } }) });
    await openModal(page);
    await sleep(500);
    const row = await rowFor(page, "MetaMask");
    if (!row) console.log("  modal body:", (await text(page, ".wm-body")).replace(/\s+/g, " ").slice(0, 300));
    const detected = row && (await row.evaluate((e) => e.closest(".wm-section").querySelector("h3").innerText.toUpperCase() === "ON THIS DEVICE" && /detected/i.test(e.innerText)));
    ok("eip6963: MetaMask announced and shown as Detected", detected);
    ok("eip6963: uses the wallet's own icon", (await row.$eval("img", (i) => i.getAttribute("src"))) === MM_ICON);
    await row.click();
    await page.waitForSelector(".wm-connected", { timeout: 15000 }).catch(() => {});
    ok("eip6963: connects", (await text(page, ".wm-connected")).includes("0x11…0000"));
    await page.click(".wm-connected");
    await page.waitForSelector(".wm-actions");
    const acct = await text(page, ".wm-body");
    ok("eip6963: account view (address, balance, copy, explorer, disconnect)", acct.includes("0x1111…0000") && /BNB|ETH/.test(acct)
      && acct.includes("Copy address") && acct.includes("View on explorer") && acct.includes("Disconnect"), acct.replace(/\s+/g, " ").slice(0, 120));
    const lastUsed = await page.evaluate(() => localStorage.getItem("proofmint.lastWallet"));
    ok("eip6963: last wallet remembered", lastUsed === "io.metamask", lastUsed);
    const disc = await page.$$(".wm-actions button");
    await disc[disc.length - 1].click();
    await page.waitForFunction(() => document.querySelector("#wallet-root .wm-trigger")?.innerText === "Connect", { timeout: 10000 }).catch(() => {});
    ok("eip6963: disconnect returns to Connect", (await text(page, "#wallet-root .wm-trigger")) === "Connect");
    await ctx.close();
  }

  // 5. Declined request (chain switch rejected in the wallet)
  {
    const { ctx, page } = await openPage(browser, "declined", { inject: fakeWallet({ flags: { isOkxWallet: true }, chainHex: "0x1", rejectSwitch: true }) });
    await openModal(page);
    await (await rowFor(page, "OKX Wallet")).click();
    await page.waitForFunction(() => document.querySelector(".wm-body")?.innerText.includes("declined"), { timeout: 15000 }).catch(() => {});
    const body = await text(page, ".wm-body");
    ok("declined: shows 'Request declined in the wallet.' and Try again", body.includes("Request declined in the wallet.") && body.includes("Try again"), body.replace(/\s+/g, " ").slice(0, 80));
    await ctx.close();
  }
} finally {
  await browser.close();
}
const failed = results.filter((r) => !r.pass).length;
console.log(`\n${results.length - failed}/${results.length} passed`);
console.log(pageErrors.length ? `Page errors:\n  ${pageErrors.join("\n  ")}` : "Page errors: none");
process.exit(failed || pageErrors.length ? 1 : 0);
