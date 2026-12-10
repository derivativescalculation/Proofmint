/* ProofMint web app. Reads the public API (/api/*); every write is signed in the user's own wallet. */
"use strict";
(() => {
  const E = window.ethers;
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const view = $("#view");
  const ONE = 10n ** 18n;

  const ABI = {
    mining: ["function claimMany(uint256[] epochList, address account) returns (uint256)"],
    erc20: [
      "function approve(address spender, uint256 amount) returns (bool)",
      "function allowance(address owner, address spender) view returns (uint256)",
      "function balanceOf(address) view returns (uint256)",
    ],
    lots: [
      "function issueLots(uint256 maxLots) returns (uint256 firstId, uint256 count)",
      "function withdraw(uint256 amount, address to)",
      "function redeem(uint256 id)",
      "function progress(address) view returns (uint256)",
      "function transferFrom(address from, address to, uint256 id)",
      "function approve(address to, uint256 id)",
      "function getApproved(uint256 id) view returns (address)",
      "function isApprovedForAll(address owner, address operator) view returns (bool)",
    ],
    market: [
      "function placeSell(address quote, uint128 price, uint128 amount, uint64 expiry) returns (uint256)",
      "function placeBuy(address quote, uint128 price, uint128 amount, uint64 expiry) returns (uint256)",
      "function cancel(uint256 id)",
      "function buy(address quote, uint256[] ids, uint256[] amounts, uint256 maxQuoteIn, uint256 deadline) returns (uint256, uint256)",
      "function sell(address quote, uint256[] ids, uint256[] amounts, uint256 minQuoteOut, uint256 deadline) returns (uint256, uint256)",
    ],
    lotMarket: [
      "function list(uint256 lotId, address quote, uint128 price, uint64 expiry)",
      "function cancelListing(uint256 lotId)",
      "function buyListing(uint256 lotId, uint256 maxPrice, uint256 deadline)",
      "function placeBid(address quote, uint128 price, uint64 quantity, uint64 expiry) returns (uint256)",
      "function cancelBid(uint256 bidId)",
      "function sellToBid(uint256 bidId, uint256[] lotIds, uint256 minPricePerLot, uint256 deadline)",
    ],
  };
  const errIface = new E.Interface([
    "error NotStarted()", "error EpochOutOfRange()", "error AlreadyClaimed()", "error NothingToIssue()",
    "error EpochNotOpen()", "error EpochNotFinal()", "error NothingToClaim()",
    "error InsufficientProgress()", "error NotAuthorized()", "error ZeroAmount()", "error InvalidOrder()",
    "error OrderNotActive()", "error NotMaker()", "error NotExpired()", "error Expired()", "error NothingFilled()",
    "error SlippageExceeded()", "error LengthMismatch()", "error UnsupportedQuote()", "error InvalidPrice()",
    "error NotListed()", "error NotSeller()", "error ExpiredOrder()", "error PriceAboveMax()", "error PriceBelowMin()",
    "error NotBidder()", "error BidExhausted()", "error DeadlinePassed()",
    "error ERC20InsufficientBalance(address sender, uint256 balance, uint256 needed)",
    "error ERC20InsufficientAllowance(address spender, uint256 allowance, uint256 needed)",
  ]);
  const ERR_TEXT = {
    ERC20InsufficientBalance: "Insufficient balance", ERC20InsufficientAllowance: "Allowance too low",
    NothingToIssue: "Not enough entitlement for a lot", InsufficientProgress: "Amount exceeds entitlement",
    SlippageExceeded: "Price moved, try again", NothingFilled: "Orders already filled", PriceAboveMax: "Price changed",
    NotListed: "No longer listed", BidExhausted: "Bid already filled", ExpiredOrder: "Expired",
    AlreadyClaimed: "Already claimed (the miner may have claimed it). Refresh", EpochNotFinal: "That epoch is still settling",
    NothingToClaim: "Nothing to claim for that epoch", EpochNotOpen: "That epoch was never opened",
  };

  const st = {
    cfg: null, account: null, signer: null, provider: null, net: null,
    ticket: { side: "buy", mode: "market", quote: null }, lotTicket: "list", sendLot: null, market: null,
  };

  // ------------------------------------------------------------------------------------------- format
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const short = (a) => (a ? `${a.slice(0, 6)}…${a.slice(-4)}` : "");
  const sym = () => esc(st.cfg.symbol);
  const ICON = {
    copy: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h8"/></svg>',
    ext: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/></svg>',
    x: '<svg width="13" height="13" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08l4.713 6.231zm-1.161 17.52h1.833L7.084 4.126H5.117z"/></svg>',
  };
  const explorerBase = () => ({ 56: "https://bscscan.com", 97: "https://testnet.bscscan.com" }[st.cfg?.chainId]);
  const addr = (a) => (a ? `<a class="addr" href="#/miner/${esc(a)}" title="${esc(a)}">${esc(short(a))}</a>` : "—");
  const copyBtn = (text) => `<button class="icon-btn" data-copy="${esc(text)}" title="Copy">${ICON.copy}</button>`;
  const tx = (h) => {
    if (!h) return "";
    const b = explorerBase();
    return b ? `<a class="addr" href="${b}/tx/${esc(h)}" target="_blank" rel="noopener">${esc(h.slice(0, 10))}…</a>` : `<span class="addr">${esc(h.slice(0, 10))}…</span>`;
  };
  const tok = (wei, dp = 4, dec = 18) => {
    if (wei === null || wei === undefined) return "—";
    const [i, f = ""] = E.formatUnits(BigInt(wei), dec).split(".");
    const fr = f.slice(0, dp).replace(/0+$/, "");
    return BigInt(i).toLocaleString("en-US") + (fr ? "." + fr : "");
  };
  const compact = (n) => {
    n = Number(n) || 0;
    const u = [[1e12, "T"], [1e9, "B"], [1e6, "M"], [1e3, "K"]].find(([v]) => Math.abs(n) >= v);
    return u ? `${(n / u[0]).toFixed(2).replace(/\.?0+$/, "")}${u[1]}` : n.toLocaleString("en-US", { maximumFractionDigits: 2 });
  };
  const hs = (v) => {
    const u = ["H/s", "kH/s", "MH/s", "GH/s", "TH/s"];
    let i = 0;
    v = Number(v) || 0;
    while (v >= 1000 && i < u.length - 1) { v /= 1000; i++; }
    return `${v.toFixed(v < 10 ? 2 : 1)} <span class="faint">${u[i]}</span>`;
  };
  const ago = (ts) => {
    if (!ts) return "";
    const d = Math.max(0, Math.floor(Date.now() / 1000 - ts));
    return d < 60 ? `${d}s` : d < 3600 ? `${Math.floor(d / 60)}m` : d < 86400 ? `${Math.floor(d / 3600)}h` : `${Math.floor(d / 86400)}d`;
  };
  const until = (ts) => ago(2 * Math.floor(Date.now() / 1000) - ts);
  const when = (ts) => `<span class="faint" title="${esc(new Date(ts * 1000).toUTCString())}">${ago(ts)}</span>`;
  const dur = (sec) => (sec % 3600 === 0 ? `${sec / 3600} h` : sec % 60 === 0 ? `${sec / 60} min` : `${sec} s`);
  const chainNow = () => Date.now() / 1000 + (st.skew || 0);
  const mmss = (s) => {
    s = Math.max(0, Math.floor(s));
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
    return (h ? `${h}:${String(m).padStart(2, "0")}` : `${m}`) + `:${String(x).padStart(2, "0")}`;
  };
  const decOf = (a) => Number(Object.entries(st.cfg.quoteDecimals || {}).find(([k]) => k.toLowerCase() === String(a).toLowerCase())?.[1] ?? 18);
  const quoteSym = (a) => esc(Object.entries(st.cfg.quotes || {}).find(([, v]) => v.toLowerCase() === String(a).toLowerCase())?.[0] || short(a));
  const quoteOpts = (sel) => Object.entries(st.cfg.quotes || {}).map(([s, a]) => `<option value="${esc(a)}"${a === sel ? " selected" : ""}>${esc(s)}</option>`).join("");
  const isMe = (a) => st.account && a && a.toLowerCase() === st.account.toLowerCase();
  const deadline = () => BigInt(Math.floor(Date.now() / 1000) + 20 * 60);
  const expiryOpts = '<option value="0">Never</option><option value="1">1 hour</option><option value="24">24 hours</option><option value="168">7 days</option>';
  const expiryFrom = (h) => (Number(h) > 0 ? BigInt(Math.floor(Date.now() / 1000 + Number(h) * 3600)) : 0n);
  const ceilDiv = (a, b) => (a + b - 1n) / b;
  const parse = (v, dec = 18) => {
    const s = String(v ?? "").trim();
    if (!s) return 0n;
    try { return E.parseUnits(s, dec); } catch { return -1n; }
  };

  // ------------------------------------------------------------------------------------------- building blocks
  const panel = (title, body, right = "") => `<section class="panel">${title !== null ? `<div class="panel-h"><h2>${title}</h2>${right}</div>` : ""}${body}</section>`;
  const table = (heads, rows, empty = "Nothing yet") =>
    rows.length
      ? `<div class="tw"><table><thead><tr>${heads.map((h) => `<th${h.startsWith(">") ? ' class="r"' : ""}>${esc(h.replace(/^>/, ""))}</th>`).join("")}</tr></thead><tbody>${rows
          .map((r) => `<tr>${r.map((c, i) => `<td${heads[i]?.startsWith(">") ? ' class="r"' : ""}>${c}</td>`).join("")}</tr>`)
          .join("")}</tbody></table></div>`
      : `<div class="empty">${esc(empty)}</div>`;
  const stat = (k, v, s = "") => `<div class="stat"><div class="k">${k}</div><div class="v">${v}</div>${s ? `<div class="s">${s}</div>` : ""}</div>`;
  const head = (title, sub = "", right = "", eyebrow = "") => `<div class="head"><div>${eyebrow ? `<p class="eyebrow">${eyebrow}</p>` : ""}<h1>${title}</h1>${sub ? `<div class="sub">${sub}</div>` : ""}</div>${right}</div>`;
  const field = (label, inner, hint = "") => `<label class="field"><span><span>${label}</span>${hint}</span>${inner}</label>`;
  const inp = (name, attrs = "", unit = "") => `<div class="input"><input name="${name}" ${attrs}>${unit ? `<span class="unit">${unit}</span>` : ""}</div>`;
  const sel = (name, opts) => `<div class="input"><select name="${name}">${opts}</select></div>`;

  // ------------------------------------------------------------------------------------------- api / toast
  async function api(path, opts) {
    const r = await fetch(`/api/${path}`, opts);
    const j = await r.json().catch(() => ({ error: `HTTP ${r.status}` }));
    if (!r.ok || j.error) throw new Error(j.error || `HTTP ${r.status}`);
    return j;
  }
  let toastTimer;
  function toast(html, kind = "ok", ms = 5000) {
    const t = $("#toast");
    t.className = `toast ${kind}`;
    t.innerHTML = `<i class="dot"></i><div>${html}</div>`;
    t.hidden = false;
    clearTimeout(toastTimer);
    if (ms) toastTimer = setTimeout(() => (t.hidden = true), ms);
  }
  function reason(e) {
    const data = e?.data || e?.info?.error?.data || e?.error?.data;
    if (typeof data === "string" && data.startsWith("0x") && data.length >= 10) {
      try { const n = errIface.parseError(data).name; return ERR_TEXT[n] || n.replace(/([a-z])([A-Z])/g, "$1 $2"); } catch { /* unknown */ }
    }
    if (e?.code === "ACTION_REJECTED" || e?.code === 4001) return "Rejected in wallet";
    return e?.shortMessage || e?.reason || e?.message || String(e);
  }

  // ------------------------------------------------------------------------------------------- wallet
  // The wallet modal (web/wallet.js: wagmi injected connector + EIP-6963) owns the connection; this page signs
  // through the EIP-1193 provider of whichever wallet it connected.
  const walletSettling = () => !st.walletReady || /^(re)?connecting$/.test(st.walletStatus || "");
  function onWallet(d) {
    const addr = d && d.address && d.provider ? E.getAddress(d.address) : null;
    const accountChanged = addr !== st.account || !st.walletReady;
    const changed = accountChanged || (d && d.status) !== st.walletStatus;
    st.account = addr;
    st.walletStatus = d ? d.status : null;
    st.walletReady = true;
    st.provider = addr ? new E.BrowserProvider(d.provider, "any") : null;
    st.signer = null;
    if (changed && st.cfg) (accountChanged ? render : softRender)();
  }
  setTimeout(() => { if (!st.walletReady) { st.walletReady = true; if (st.cfg) render(); } }, 3000); // wallet script unavailable
  window.addEventListener("proofmint:wallet", (e) => onWallet(e.detail));
  if (window.ProofMintWallet?.state) onWallet(window.ProofMintWallet.state);

  /** Opens the wallet modal and resolves once an account is connected (rejects quietly if it is closed). */
  function connect() {
    return new Promise((resolve, reject) => {
      if (st.account) return resolve();
      const w = window.ProofMintWallet;
      if (!w) return reject(new Error("Wallet unavailable"));
      let timer;
      const done = (fn) => {
        clearTimeout(timer);
        window.removeEventListener("proofmint:wallet", onW);
        window.removeEventListener("proofmint:wallet-modal", onM);
        fn();
      };
      const onW = (e) => { if (e.detail?.address) done(resolve); };
      const onM = () => { timer = setTimeout(() => { if (!st.account) done(() => reject(Object.assign(new Error("Not connected"), { reported: true }))); }, 1500); };
      window.addEventListener("proofmint:wallet", onW);
      window.addEventListener("proofmint:wallet-modal", onM);
      w.open();
    });
  }
  async function ensureChain() {
    const want = BigInt(st.cfg.chainId);
    if ((await st.provider.getNetwork()).chainId === want) return;
    const hex = "0x" + want.toString(16);
    try {
      await st.provider.send("wallet_switchEthereumChain", [{ chainId: hex }]);
    } catch (e) {
      const bsc = { 56: ["BNB Smart Chain", "https://bsc-dataseed.bnbchain.org", "https://bscscan.com"],
                    97: ["BNB Smart Chain Testnet", "https://data-seed-prebsc-1-s1.bnbchain.org:8545", "https://testnet.bscscan.com"] }[st.cfg.chainId];
      if (!bsc || !(e?.error?.code === 4902 || e?.code === 4902)) throw e;
      await st.provider.send("wallet_addEthereumChain", [{ chainId: hex, chainName: bsc[0], rpcUrls: [bsc[1]], blockExplorerUrls: [bsc[2]],
        nativeCurrency: { name: "BNB", symbol: "BNB", decimals: 18 } }]);
    }
  }
  async function needWallet() {
    await connect();
    await ensureChain();
    st.signer = await st.provider.getSigner(st.account);
  }
  const C = (key, abi) => new E.Contract(st.cfg.contracts[key], ABI[abi], st.signer);
  const erc20 = (a) => new E.Contract(a, ABI.erc20, st.signer);

  async function send(label, fn) {
    try {
      await needWallet();
      toast(`${esc(label)} · confirm in wallet`, "pending", 0);
      const t = await fn();
      toast(`${esc(label)} · pending ${tx(t.hash)}`, "pending", 0);
      const rc = await t.wait();
      if (rc.status !== 1) throw new Error("Transaction reverted");
      toast(`${esc(label)} · confirmed ${tx(t.hash)}`, "ok", 6000);
      return rc;
    } catch (e) {
      toast(`${esc(label)} failed · ${esc(reason(e))}`, "err", 10000);
      e.reported = true;
      throw e;
    }
  }
  async function allow(token, spender, amount, label) {
    const have = await erc20(token).allowance(st.account, spender);
    if (have < amount) await send(`Approve ${label}`, () => erc20(token).approve(spender, amount));
  }
  async function approveLot(id) {
    const lots = C("MiningLots", "lots");
    const lm = st.cfg.contracts.LotMarket;
    if (await lots.isApprovedForAll(st.account, lm)) return;
    if ((await lots.getApproved(id)).toLowerCase() !== lm.toLowerCase()) await send(`Approve lot #${id}`, () => lots.approve(lm, id));
  }

  // ------------------------------------------------------------------------------------------- overview
  /** "500 PROOF below 4.5 GH/s, 2,000 from 4.5 GH/s, 20,000 from 45 GH/s" (participation tiers), or the halving rule. */
  function emissionRule(c) {
    const s = sym();
    const rate = (h) => { const [v, u] = hs(h).replace(/<[^>]+>/g, "").split(" "); return `${parseFloat(v)} ${u}`; };
    if (!c.tiers || !c.tiers.length) return `${tok(c.initialEpochReward, 0)} ${s} per epoch, halving every ${Number(c.halvingInterval).toLocaleString("en-US")} epochs`;
    const parts = [`${tok(c.initialEpochReward, 0)} ${s} below ${rate(c.tiers[0].hashrate)}`]
      .concat(c.tiers.map((t) => `${tok(t.reward, 0)} from ${rate(t.hashrate)}`));
    return parts.join(", ");
  }
  const CHECK = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><path d="M5 12.5 10 17 19 7"/></svg>';
  const clockHtml = (until) => {
    const units = until - chainNow() >= 86400 ? [["d", "days"], ["h", "hrs"], ["m", "min"], ["s", "sec"]] : [["h", "hrs"], ["m", "min"], ["s", "sec"]];
    return `<div class="clock" data-clock="${until}">${units.map(([k, u], i) =>
      `${i ? '<span class="sep">:</span>' : ""}<div class="unit"><span class="n" data-u="${k}">00</span><span class="u">${u}</span></div>`).join("")}</div>`;
  };
  const hitHex = (h) => { try { return BigInt(h).toString(16).padStart(64, "0"); } catch { return ""; } };

  function chartHtml(epochs) {
    const list = epochs.slice().sort((a, b) => a.epoch - b.epoch).slice(-48);
    if (!list.length) return "";
    // Fixed 48 slots ending at the latest epoch: history fills in from the right as the chain grows.
    const SLOTS = 48, w = 10;
    const last = list[list.length - 1].epoch;
    const byEpoch = new Map(list.map((e) => [e.epoch, e]));
    const max = Math.max(...list.map((e) => Number(e.hashrateEstimate) || 0), 1);
    let bars = "";
    for (let i = 0; i < SLOTS; i++) {
      const ep = last - (SLOTS - 1 - i);
      const e = ep >= 0 ? byEpoch.get(ep) : null;
      const v = e ? Number(e.hashrateEstimate) || 0 : 0;
      const h = v ? Math.max(3, (v / max) * 92) : 1.5;
      const rect = `<rect class="bar${v ? " has" : ""}" x="${i * w + 2}" y="${100 - h}" width="${w - 4}" height="${h}"><title>Epoch ${ep}: ${e ? `${hs(v).replace(/<[^>]+>/g, "")}, ${e.proofs} proofs` : "no proofs"}</title></rect>`;
      bars += ep >= 0 ? `<a href="#/epoch/${ep}">${rect}</a>` : rect;
    }
    const first = Math.max(0, last - (SLOTS - 1));
    return `<div class="chart"><svg viewBox="0 0 ${SLOTS * w} 100" preserveAspectRatio="none" role="img" aria-label="Hashrate by epoch">${bars}</svg>
      <div class="axis"><span>EPOCH ${first.toLocaleString("en-US")}</span><span>PEAK ${hs(max).replace(/<[^>]+>/g, "")}</span><span>EPOCH ${last.toLocaleString("en-US")}</span></div></div>`;
  }

  function ledgerHtml(proofs) {
    if (!proofs.length) return `<div class="ledger"><div class="empty">The first inscriptions appear here when mining opens.</div></div>`;
    return `<div class="ledger">${proofs.map((p) => {
      const hx = hitHex(p.hit);
      return `<a class="row" href="#/epoch/${esc(p.epoch)}">
        <span class="id">#${String(p.proofId).padStart(4, "0")}</span>
        <span class="hash" title="hit 0x${hx}"><i>0x</i>${hx.slice(0, 14)}<i>…</i>${hx.slice(-6)}</span>
        <span class="addr">${esc(short(p.beneficiary))}</span>
        <span class="faint mono">Epoch ${esc(p.epoch)}</span>
        <span class="r faint mono">${ago(p.ts)}</span></a>`;
    }).join("")}</div>`;
  }

  async function overview() {
    const [n, epochs, proofs, an] = await Promise.all([api("network"), api("epochs?limit=48"), api("proofs?limit=8"), api("anomalies").catch(() => ({ alerts: [] }))]);
    st.net = n;
    st.skew = n.chainTime - Date.now() / 1000;
    const c = st.cfg;
    const L = c.epochLength;
    const cur = n.currentEpoch;
    const start = n.epochEndsAt - L;
    const s = sym();
    const supplyPct = Number((BigInt(n.totalSupply) * 10000n) / BigInt(n.cap)) / 100;
    const opens = new Date(c.genesis * 1000).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "UTC" });
    const verified = c.chainId === 56 ? `https://repo.sourcify.dev/56/${c.contracts.ProofMining}` : null;
    let h = `<section class="hero">
      <div>
        <p class="eyebrow"><i class="dot ${n.started ? "live" : "off"}"></i>${n.started ? `Live on ${{ 56: "BNB Chain", 97: "BSC Testnet" }[c.chainId] || `chain ${c.chainId}`}` : `Mining opens ${esc(opens)} UTC`}</p>
        <h1><span class="nw">GPU proof-of-work,</span><br><em class="nw">settled on-chain.</em></h1>
        <p class="lede">Mine ${s} with your own GPU. A contract on BNB Smart Chain verifies every proof and splits each epoch's reward by verified work. No pool or operator sits in between.</p>
        <div class="cta"><a class="btn primary lg" href="#/mine">Start mining <span class="arrow">→</span></a><a class="btn lg ghost" href="#/explorer">Explore proofs</a></div>
        <div class="trust">
          ${verified ? `<a href="${verified}" target="_blank" rel="noopener">${CHECK}Source verified</a>` : ""}
          <span>${CHECK}Immutable, no admin keys</span>
          <a href="https://github.com/derivativescalculation/Proofmint" target="_blank" rel="noopener">${CHECK}Open source</a>
        </div>
      </div>
      <div class="epoch-card">
        <div class="top"><span class="label">${cur === null ? "Mining opens in" : `Epoch ${cur.toLocaleString("en-US")} ends in`}</span>
          ${n.started ? '<span class="tag live">Live</span>' : '<span class="tag warn">Pre-launch</span>'}</div>
        ${clockHtml(n.epochEndsAt)}
        <div class="progress"><i data-from="${start}" data-len="${L}" style="width:0"></i></div>
        <dl>
          <div><dt>${cur === null ? "First epoch reward" : "This epoch"}</dt><dd>${tok(n.currentEpochReward || c.initialEpochReward, 0)} ${s}</dd></div>
          <div><dt>${c.tiers && c.tiers.length ? "Next epoch" : "Epoch length"}</dt><dd>${c.tiers && c.tiers.length && n.nextEpochReward !== undefined && cur !== null ? `${tok(n.nextEpochReward, 0)} ${s}` : c.tiers && c.tiers.length ? `${tok(c.initialEpochReward, 0)} ${s}` : dur(L)}</dd></div>
          <div><dt>Mining fee</dt><dd>${c.miningFeeBps ? `${c.miningFeeBps / 100}%` : "None"}</dd></div>
          <div><dt>Supply left</dt><dd>${compact(Number(E.formatUnits(BigInt(c.maxSupply || c.cap) - BigInt(n.emissionAssigned || n.totalSupply))))}</dd></div>
        </dl>
        <p class="card-note">${c.tiers && c.tiers.length
          ? `Each ${dur(L)} epoch's reward is shared by all miners by verified work. It grows with network hashrate: ${emissionRule(c)}. Mining ends when the ${compact(Number(E.formatUnits(c.maxSupply || c.cap)))} cap is reached.`
          : `Every ${dur(L)}, ${tok(n.currentEpochReward || c.initialEpochReward, 0)} ${s} is shared by all miners by verified work. It halves every ${Number(c.halvingInterval).toLocaleString("en-US")} epochs.`}${c.miningFeeBps ? ` Miners receive ${100 - c.miningFeeBps / 100}%; ${c.miningFeeBps / 100}% is minted to the project's fee wallet.` : ""}</p>
      </div>
    </section>
    <section class="ribbon">
      ${stat("Network hashrate", hs(n.hashrateEstimate24), "24-epoch average")}
      ${stat("Proofs inscribed", compact(n.proofCount), "verified by the contract")}
      ${stat("Supply mined", `${compact(Number(E.formatUnits(n.totalSupply)))}<span class="u">${s}</span>`, `${supplyPct.toFixed(supplyPct < 1 ? 3 : 1)}% of ${compact(Number(E.formatUnits(n.cap)))} cap`)}
      ${n.lots ? stat("Lots outstanding", compact(n.lots.outstanding), `${tok(n.lots.backingHeld, 0)} ${s} held as backing`) : stat("Epochs mined", compact(n.lastOpenedEpoch))}
    </section>`;
    const chart = chartHtml(epochs);
    if (chart) h += `<section class="section"><div class="section-h"><h2>Hashrate by epoch</h2><a href="#/explorer">All epochs →</a></div>${chart}</section>`;
    h += `<section class="section"><div class="section-h"><h2>Latest inscriptions</h2><a href="#/explorer/proofs">All proofs →</a></div>${ledgerHtml(proofs)}</section>`;
    h += `<section class="section"><div class="section-h"><h2>How it works</h2><a href="#/mine">Mining guide →</a></div>
      <div class="how">
        <div><span class="n">01 · HASH</span><h3>Your GPU does the work</h3><p>The miner runs Autolykos v2, a memory-hard algorithm, against the current epoch's on-chain challenge. This is ProofMint's own competition: you are not mining BNB, and BNB Chain's consensus is unchanged.</p></div>
        <div><span class="n">02 · PROVE</span><h3>The chain checks it</h3><p>Every solution is verified by the contract before it counts. Accepted proofs are inscribed on-chain with their hash.</p></div>
        <div><span class="n">03 · CLAIM</span><h3>Rewards settle each epoch</h3><p>Every ${dur(L)} the epoch's reward is split by verified work${c.tiers && c.tiers.length ? ", and the reward grows as more miners join" : ""}. Take it as ${s} or as tradeable mining lots.</p></div>
      </div></section>`;
    const alerts = (an.alerts || []).slice(-5).reverse();
    if (alerts.length) {
      h += `<section class="section"><div class="section-h"><h2>Monitoring</h2></div>${panel(null, table(["Signal", "Epoch", "Detail"], alerts.map(({ type, epoch, ...r }) =>
        [`<span class="tag warn">${esc(String(type).replace(/_/g, " "))}</span>`, esc(epoch ?? "—"),
         `<span class="muted">${Object.entries(r).filter(([k]) => !["note", "tx", "lived_blocks"].includes(k)).map(([k, v]) => {
            const val = /hashrate|trailing_median/.test(k) ? hs(v).replace(/<[^>]+>/g, "") : k === "share" ? `${(v * 100).toFixed(1)}%`
              : Array.isArray(v) ? v.map((x) => (/^0x[0-9a-fA-F]{40}$/.test(String(x)) ? short(x) : x)).join(", ")
              : /^0x[0-9a-fA-F]{40}$/.test(String(v)) ? short(v) : typeof v === "number" ? compact(v) : v;
            return `${esc(k.replace(/_/g, " "))} ${esc(val)}`;
          }).join(" · ")}</span>`])))}</section>`;
    }
    h += `<section class="section"><div class="section-h"><h2>Contracts</h2><span class="faint mono" style="font-size:12px">${{ 56: "BNB SMART CHAIN", 97: "BSC TESTNET" }[c.chainId] || `CHAIN ${c.chainId}`}</span></div>
      ${panel(null, table(["Contract", "Address", ""], Object.entries(c.contracts).map(([k, a]) =>
        [esc(k), `<span class="mono">${esc(a)}</span>`, `<div class="r">${copyBtn(a)}${explorerBase() ? ` <a class="icon-btn" href="${explorerBase()}/address/${esc(a)}" target="_blank" rel="noopener" title="View on explorer">${ICON.ext}</a>` : ""}</div>`])))}</section>`;
    return h;
  }

  // ------------------------------------------------------------------------------------------- explorer
  async function explorer(tab = "epochs") {
    const tabs = `<div class="tabs">${[["epochs", "Epochs"], ["proofs", "Proofs"], ["miners", "Miners"]].map(([k, l]) =>
      `<a href="#/explorer${k === "epochs" ? "" : "/" + k}" class="${tab === k ? "on" : ""}">${l}</a>`).join("")}</div>`;
    let body;
    if (tab === "proofs") {
      const ps = await api("proofs?limit=100");
      body = proofTable(ps);
    } else if (tab === "miners") {
      const ms = await api("miners?limit=100");
      body = table(["#", "Miner", ">Work", ">Share"], ms.map((m, i) => [`<span class="faint">${i + 1}</span>`, addr(m.miner), compact(m.work), `${(m.share * 100).toFixed(2)}%`]), "No miners yet");
    } else {
      const es = await api("epochs?limit=100");
      body = table(["Epoch", ">Proofs", ">Miners", ">Work", ">Hashrate"], es.map((e) =>
        [`<a href="#/epoch/${e.epoch}">${e.epoch.toLocaleString("en-US")}</a>`, e.proofs, e.miners, compact(e.work), hs(e.hashrateEstimate)]), "No epochs yet");
    }
    return `${head("Explorer", "Every epoch, proof and miner, read from the chain.", "", "Ledger")}
      <form class="search" id="search"><div class="input"><input name="q" aria-label="Search epoch, address or lot" placeholder="Search epoch, address or lot #id" autocomplete="off" spellcheck="false"></div><button class="btn">Search</button></form>
      ${tabs}${panel(null, body)}`;
  }
  const proofTable = (ps) => table(["Proof", "Epoch", "Miner", ">Difficulty", ">Tip", "Tx", ">Age"], ps.map((p) =>
    [`#${esc(p.proofId)}`, `<a href="#/epoch/${esc(p.epoch)}">${esc(p.epoch)}</a>`, addr(p.beneficiary), compact(p.difficulty),
     `${(Number(p.tipBps) / 100).toFixed(1)}%`, tx(p.tx), when(p.ts)]), "No proofs yet");

  async function epochPage(n) {
    const d = await api(`epochs/${encodeURIComponent(n)}`);
    const work = d.proofs.reduce((s, p) => s + BigInt(p.difficulty), 0n);
    const miners = new Set(d.proofs.map((p) => p.beneficiary)).size;
    return `${head(`Epoch ${Number(d.epoch).toLocaleString("en-US")}`, "", `<div class="inline"><a class="btn sm ghost" href="#/epoch/${Math.max(0, d.epoch - 1)}">←</a><a class="btn sm ghost" href="#/epoch/${d.epoch + 1}">→</a></div>`, "Ledger · Epoch")}
      <section class="panel statline">${stat("Proofs", d.proofs.length)}${stat("Miners", miners)}${stat("Total work", compact(work.toString()))}</section>
      <div class="mt">${panel("Proofs", proofTable(d.proofs))}</div>`;
  }

  function minerChart(series, cfg) {
    if (!series.length) return `<div class="mchart"><div class="empty">The chart fills in once mining opens.</div></div>`;
    const W = 480, H = 150, n = series.length, max = Math.max(...series.map((p) => p.hashrate)) || 1;
    const x = (i) => (n === 1 ? W / 2 : (i * W) / (n - 1)), y = (v) => H - (v / max) * (H - 6);
    const line = series.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.hashrate).toFixed(1)}`).join("");
    const grid = [0.25, 0.5, 0.75, 1].map((f) => { const g = (H - f * (H - 6)).toFixed(1); return `<line x1="0" x2="${W}" y1="${g}" y2="${g}"/>`; }).join("");
    const hit = series.map((p, i) => `<rect x="${(x(i) - W / n / 2).toFixed(1)}" y="0" width="${(W / n).toFixed(1)}" height="${H}"><title>Epoch ${p.epoch}${p.partial ? " (in progress)" : ""}: ${hs(p.hashrate).replace(/<[^>]+>/g, "")}, ${p.proofs} proof${p.proofs === 1 ? "" : "s"}</title></rect>`).join("");
    const plain = (v) => hs(v).replace(/<[^>]+>/g, "");
    const t = (e) => new Date((cfg.genesis + e * cfg.epochLength) * 1000).toISOString().slice(11, 16);
    const ticks = [0, Math.round((n - 1) / 3), Math.round((2 * (n - 1)) / 3), n - 1].filter((v, i, a) => a.indexOf(v) === i);
    return `<div class="mchart"><div class="ylab"><span>${plain(max)}</span><span>${plain(max / 2)}</span><span>0</span></div>
      <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Hashrate by epoch">
        <defs><linearGradient id="mfill" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="var(--accent)" stop-opacity=".3"/><stop offset="1" stop-color="var(--accent)" stop-opacity="0"/></linearGradient></defs>
        <g class="grid">${grid}</g><path class="area" d="${line}L${W},${H}L0,${H}Z"/><path class="line" d="${line}"/><g class="hit">${hit}</g></svg>
      <div class="xlab">${ticks.map((i) => `<span>${i === n - 1 ? "now" : t(series[i].epoch)}</span>`).join("")}</div></div>`;
  }

  const ring = (n, label, on) => `<div class="ring${on ? " on" : ""}"><svg viewBox="0 0 120 120" aria-hidden="true"><circle cx="60" cy="60" r="52"/></svg><div><b>${n}</b><span>${label}</span></div></div>`;

  async function minerPage(a, tab = "rigs") {
    if (!E.isAddress(a)) throw new Error("Not an address");
    const m = await api(`miners/${a}`);
    const s = sym(), d = m.stats, me = isMe(m.address);
    const P = (v, dp = 2) => `${tok(v, dp)} <span class="faint">${s}</span>`;
    const pct = (f) => `${(f * 100).toFixed(f && f < 0.001 ? 3 : 1)}%`;
    const online = d.rigs.filter((r) => r.active).length, idle = d.rigs.length - online;
    const card = (k, v, sub) => `<div class="mcard"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${sub}</div></div>`;
    const cards = `<div class="mcards">
      ${card("Unclaimed", P(d.unclaimed), d.unclaimedEpochs ? `${d.unclaimedEpochs} epoch${d.unclaimedEpochs > 1 ? "s" : ""} ready${me ? ' · <a href="#/portfolio">claim</a>' : ""}` : "pending payout")}
      ${d.hashrate1h > 0 ? card("Hashrate · 1 h", hs(d.hashrate1h), '<span class="dot live"></span> updates live')
        : card("Hashrate · 1 h", "—", online ? "between proofs · see the 24 h rate" : "no proofs in the last hour")}
      ${card("Proofs · 24 h", d.proofs24h.toLocaleString("en-US"), `${pct(d.share24h)} of network work`)}
      ${card("Earnings · 24 h", P(d.estPerDay, 0), "at current share")}</div>`;
    const kv = (rows) => `<dl class="kv">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>`;
    const status = `<div class="panel-b mstatus">
        <div class="rings">${ring(online, `active rig${online === 1 ? "" : "s"}`, online > 0)}${ring(idle, `idle rig${idle === 1 ? "" : "s"}`, false)}</div>
        ${kv([["Last proof", d.lastProof ? `${ago(d.lastProof)} ago` : "—"], ["Hashrate (24 h)", hs(d.hashrate24h)], ["This epoch (est.)", P(d.inProgress)],
              ["Total claimed", P(d.claimedTotal)], ["Wallet balance", P(m.proofBalance)],
              ...(m.lots ? [["Lots held", m.lots.held], ["Lot entitlement", P(m.lots.entitlement)]] : [])])}</div>`;
    const base = `#/miner/${esc(m.address)}`;
    const brag = d.proofs24h > 0
      ? `Mining $PROOF on BNB Chain with my GPU: ${d.proofs24h.toLocaleString("en-US")} proof${d.proofs24h === 1 ? "" : "s"} in the last 24 h.`
      : "Mining $PROOF on BNB Chain with my GPU.";
    const share = `https://x.com/intent/tweet?text=${encodeURIComponent(brag)}&url=${encodeURIComponent(`${location.origin}/#/miner/${m.address}`)}&via=${XT.handle}`;
    const shareBtn = `<a class="btn sm" href="${esc(share)}" target="_blank" rel="noopener">${ICON.x}Share my stats</a>`;
    const pills = `<div class="pills">${[["rigs", "Rigs"], ["proofs", "Proofs"], ["payouts", "Payouts"], ["lots", "Lots"]].map(([k, l]) =>
      `<a href="${base}${k === "rigs" ? "" : "/" + k}" class="${tab === k ? "on" : ""}">${l}</a>`).join("")}</div>`;
    let body;
    if (tab === "proofs") body = proofTable(m.proofs);
    else if (tab === "payouts") body = table(["Epoch", ">Amount", "Tx", ">Age"], m.claims.slice().reverse().map((c) =>
      [`<a href="#/epoch/${esc(c.epoch)}">${esc(c.epoch)}</a>`, P(c.amount), tx(c.tx), when(c.ts)]), "No payouts yet.");
    else if (tab === "lots") body = table(["Event", "Lot", ">Amount", "Tx", ">Age"], (m.lots ? m.lots.events : []).slice().reverse().map((e) =>
      [esc({ Credited: "Credited", LotIssued: "Lot issued", Withdrawn: "Withdrawn" }[e.event] || e.event), e.id !== undefined ? `<a href="#/lot/${esc(e.id)}">#${esc(e.id)}</a>` : "—",
       e.amount !== undefined ? P(e.amount) : "—", tx(e.tx), when(e.ts)]), "No lot activity yet");
    else body = table(["Rig (gas wallet)", ">Hashrate · 24 h", ">Proofs · 24 h", ">All proofs", ">Last proof", "Status"], d.rigs.map((r) =>
      [explorerBase() ? `<a class="addr" href="${explorerBase()}/address/${esc(r.address)}" target="_blank" rel="noopener" title="${esc(r.address)}">${esc(short(r.address))}</a>` : esc(short(r.address)), hs(r.hashrate24h), r.proofs24h, r.proofs, when(r.lastProof), `<span class="tag${r.active ? " live" : ""}">${r.active ? '<span class="dot live"></span>online' : "idle"}</span>`]),
      "No rigs yet. Each gas wallet that submits proofs for this address shows up here.");
    return `${head(`<span class="mono" style="font-size:18px">${esc(m.address)}</span> ${copyBtn(m.address)}`, me ? '<a href="#/portfolio">Your address</a>' : "", shareBtn, "Miner")}
      ${cards}
      <div class="mgrid">${panel("Mining status", status)}
      ${panel("Hashrate", minerChart(d.series, st.cfg), '<span class="faint mono" style="font-size:11px">LAST 24 EPOCHS · FROM VERIFIED PROOFS</span>')}</div>
      <section class="mt"><div class="mact"><h2>Activity</h2>${pills}</div>${panel(null, body)}</section>`;
  }

  async function lotPage(id) {
    let l;
    try {
      l = await api(`lots/${encodeURIComponent(id)}`);
    } catch (e) {
      if (/not found/i.test(e.message)) return `<div class="panel center"><h1>Lot #${esc(id)} does not exist</h1><p>No lot with this number has been issued.</p><a class="btn" href="#/trade/lots">Lot market</a></div>`;
      throw e;
    }
    if (!l.miner || l.miner === E.ZeroAddress) return `<div class="panel center"><h1>Lot #${esc(id)} does not exist</h1><p>No lot with this number has been issued.</p><a class="btn" href="#/trade/lots">Lot market</a></div>`;
    const kind = (h) => (h.from !== undefined ? (h.from === E.ZeroAddress ? "Minted" : h.to === E.ZeroAddress ? "Burned" : "Transfer") : h.entitlementStart !== undefined ? "Issued" : "Redeemed");
    return `${head(`Lot #${esc(l.id)}`, "", l.redeemed ? '<span class="tag">Redeemed</span>' : '<span class="tag live">Backed</span>', "Mining lot")}
      <div class="cols wide-left"><div class="stack">
        ${panel("Details", `<div class="panel-b"><dl class="kv">
          <dt>Value</dt><dd>${tok(l.lotSize)} ${sym()}</dd>
          <dt>Owner</dt><dd>${l.owner ? addr(l.owner) : "—"}</dd>
          <dt>Mined by</dt><dd>${addr(l.miner)}</dd>
          <dt>Issued</dt><dd>${esc(new Date(l.issuedAt * 1000).toUTCString())}</dd>
          <dt>Entitlement range</dt><dd class="mono">${tok(l.entitlementStart)} → ${tok(BigInt(l.entitlementStart) + BigInt(l.lotSize))}</dd></dl></div>`)}
        ${panel("History", table(["Event", "From → To", "Tx", ">Age"], l.history.filter((h) => !(h.from !== undefined && (h.from === E.ZeroAddress || h.to === E.ZeroAddress))).map((h) =>
          [kind(h), h.from !== undefined ? `${addr(h.from)} → ${addr(h.to)}` : addr(h.owner || h.miner), tx(h.tx), when(h.ts)])))}
      </div>${panel("Backing", `<div class="panel-b muted" style="font-size:13px">Redeemable for exactly ${tok(l.lotSize)} ${sym()} held by the lots contract, from verified, epoch-settled mining rewards.</div>`)}</div>`;
  }

  // ------------------------------------------------------------------------------------------- trade
  async function loadMarket() {
    st.market = await api("market");
    return st.market;
  }
  /** Wallet balances for the ticket (read through the wallet, only when it is on the right chain). */
  async function loadBalances() {
    st.bal = null;
    if (!st.account || !st.provider) return;
    try {
      if ((await st.provider.getNetwork()).chainId !== BigInt(st.cfg.chainId)) return;
      const rd = (a) => new E.Contract(a, ABI.erc20, st.provider);
      const quotes = Object.values(st.cfg.quotes || {});
      const [proof, ...qs] = await Promise.all([rd(st.cfg.contracts.ProofToken).balanceOf(st.account), ...quotes.map((q) => rd(q).balanceOf(st.account))]);
      st.bal = { proof, quote: Object.fromEntries(quotes.map((q, i) => [q.toLowerCase(), qs[i]])) };
    } catch { st.bal = null; }
  }
  const balOf = (token) => (!st.bal ? null : token.toLowerCase() === st.cfg.contracts.ProofToken.toLowerCase() ? st.bal.proof : st.bal.quote[token.toLowerCase()] ?? null);
  const mstat = (k, v, s = "") => `<div class="mstat"><span class="k">${k}</span><span class="v">${v}</span>${s ? `<span class="s">${s}</span>` : ""}</div>`;
  const sameAddr = (a, b) => String(a || "").toLowerCase() === String(b || "").toLowerCase();

  function route(side, quote, want) {
    // Instant order: walk the best opposite orders for `quote` (never your own) until `want` PROOF is covered.
    const bps = BigInt(st.cfg.takerFeeBps || 0);
    const book = st.market.orders.filter((o) => sameAddr(o.quote, quote) && o.side === (side === "buy" ? "sell" : "buy") && !isMe(o.maker))
      .sort((a, b) => (side === "buy" ? (BigInt(a.price) < BigInt(b.price) ? -1 : 1) : (BigInt(a.price) > BigInt(b.price) ? -1 : 1)));
    const fills = [];
    let left = want, gross = 0n, fee = 0n;
    for (const o of book) {
      if (left <= 0n) break;
      const amt = left < BigInt(o.remaining) ? left : BigInt(o.remaining);
      const q = side === "buy" ? ceilDiv(amt * BigInt(o.price), ONE) : (amt * BigInt(o.price)) / ONE;
      if (q === 0n) continue;
      fills.push({ id: BigInt(o.id), amt });
      gross += q;
      fee += (q * bps) / 10000n;
      left -= amt;
    }
    const liquidity = book.reduce((x, o) => x + BigInt(o.remaining), 0n);
    return { fills, filled: want - left, gross, fee, total: side === "buy" ? gross + fee : gross - fee, liquidity };
  }

  function marketStats(quote) {
    const os = st.market.orders.filter((o) => sameAddr(o.quote, quote));
    const asks = os.filter((o) => o.side === "sell").map((o) => BigInt(o.price)).sort((a, b) => (a < b ? -1 : 1));
    const bids = os.filter((o) => o.side === "buy").map((o) => BigInt(o.price)).sort((a, b) => (a > b ? -1 : 1));
    const trades = st.market.trades.filter((t) => sameAddr(t.quote, quote));
    const last = trades[0] ? (BigInt(trades[0].quoteAmount) * ONE) / BigInt(trades[0].amount) : null;
    const dayAgo = Date.now() / 1000 - 86400;
    const vol = trades.filter((t) => t.ts >= dayAgo).reduce((x, t) => x + BigInt(t.quoteAmount), 0n);
    return { ask: asks[0] ?? null, bid: bids[0] ?? null, last, lastSide: trades[0]?.takerSide, vol, trades };
  }

  function marketBar(quote) {
    const m = marketStats(quote);
    const d = decOf(quote), q = quoteSym(quote);
    const px = (v) => (v === null ? '<span class="faint">—</span>' : `${tok(v, 6, d)} <span class="u">${q}</span>`);
    const quotes = Object.entries(st.cfg.quotes || {});
    return `<section class="mkt-bar">
      <div class="pair"><span class="pair-name">${sym()}<i>/</i>${q}</span>
        ${quotes.length > 1 ? `<div class="seg">${quotes.map(([s, a]) => `<button type="button" data-quote-tab="${esc(a)}" class="${sameAddr(a, quote) ? "on" : ""}">${esc(s)}</button>`).join("")}</div>` : ""}</div>
      <div class="mkt-stats">
        ${mstat("Last price", m.last === null ? '<span class="faint">No trades yet</span>' : `<span class="${m.lastSide === "sell" ? "down" : "up"}">${tok(m.last, 6, d)}</span> <span class="u">${q}</span>`)}
        ${mstat("Buy now from", px(m.ask), "lowest sell offer")}
        ${mstat("Sell now at", px(m.bid), "highest buy offer")}
        ${mstat("24h volume", `${tok(m.vol, 2, d)} <span class="u">${q}</span>`)}
      </div></section>`;
  }

  function bookHtml(quote) {
    const os = st.market.orders.filter((o) => sameAddr(o.quote, quote));
    const asks = os.filter((o) => o.side === "sell").sort((a, b) => (BigInt(a.price) < BigInt(b.price) ? -1 : 1)).slice(0, 12);
    const bids = os.filter((o) => o.side === "buy").sort((a, b) => (BigInt(a.price) > BigInt(b.price) ? -1 : 1)).slice(0, 12);
    const d = decOf(quote);
    if (!asks.length && !bids.length) {
      return `<div class="empty-cta"><b>No orders yet for ${sym()}/${quoteSym(quote)}</b><p>Be the first: set the price you want to buy or sell at, and your order waits here for others.</p>
        <button type="button" class="btn sm" data-ticket="mode" data-v="limit">Set your price</button></div>`;
    }
    const cum = (list) => { let c = 0n; return list.map((o) => (c += BigInt(o.remaining))); };
    const ca = cum(asks), cb = cum(bids);
    const max = [...ca, ...cb].reduce((m, x) => (x > m ? x : m), 1n);
    const row = (o, c, cls) => {
      const w = Number((c * 100n) / max);
      return `<tr class="${cls}" data-price="${esc(E.formatUnits(o.price, d))}" title="Click to use this price" style="background:linear-gradient(to left, var(--${cls}-bg) ${w}%, transparent ${w}%)"><td>${tok(o.price, 6, d)}</td><td class="r">${isMe(o.maker) ? '<span class="tag-mine">you</span> ' : ""}${tok(o.remaining, 4)}</td><td class="r">${tok(c, 2)}</td></tr>`;
    };
    const spread = asks[0] && bids[0] ? `Spread ${tok(BigInt(asks[0].price) - BigInt(bids[0].price), 6, d)} ${quoteSym(quote)}` : asks[0] ? "No buy offers yet" : "No sell offers yet";
    return `<div class="book-legend"><span><i class="sw ask"></i>Selling ${sym()}</span><span><i class="sw bid"></i>Buying ${sym()}</span><span class="faint">Click a row to use its price</span></div>
      <div class="tw"><table class="book"><thead><tr><th>Price (${quoteSym(quote)})</th><th class="r">Amount (${sym()})</th><th class="r">Total</th></tr></thead><tbody>
      ${asks.map((o, i) => [o, ca[i]]).reverse().map(([o, c]) => row(o, c, "ask")).join("")}
      <tr class="spread"><td colspan="3">${spread}</td></tr>
      ${bids.map((o, i) => row(o, cb[i], "bid")).join("")}</tbody></table></div>`;
  }

  function ticketHtml() {
    const t = st.ticket;
    const q = quoteSym(t.quote);
    const s = sym();
    const side = `<div class="seg full side">${["buy", "sell"].map((v) => `<button type="button" data-ticket="side" data-v="${v}" class="${t.side === v ? "on" : ""}">${v === "buy" ? "Buy" : "Sell"} ${s}</button>`).join("")}</div>`;
    const mode = `<div class="mode-tabs">${[["market", "Instant"], ["limit", "Set your price"]].map(([v, l]) => `<button type="button" data-ticket="mode" data-v="${v}" class="${t.mode === v ? "on" : ""}">${l}</button>`).join("")}</div>
      <p class="mode-hint">${t.mode === "market" ? "Fills right away at the best prices in the book." : "Your order waits in the book until someone takes it. Cancel any time."}</p>`;
    const balToken = t.side === "sell" ? st.cfg.contracts.ProofToken : t.quote;
    const b = balOf(balToken);
    const balLine = b === null ? "" : `<span class="bal">Balance <b>${tok(b, 4, balToken === t.quote ? decOf(t.quote) : 18)} ${t.side === "sell" ? s : q}</b>${t.side === "sell" && b > 0n ? ` <button type="button" class="linkish" data-max="${esc(E.formatUnits(b))}">Max</button>` : ""}</span>`;
    const amount = field(`Amount (${s})`, inp("amount", 'inputmode="decimal" placeholder="0.0" autocomplete="off"', s), balLine);
    const body = t.mode === "market"
      ? amount
      : `${field(`Price per ${s}`, inp("price", 'inputmode="decimal" placeholder="0.0" autocomplete="off"', q), '<span class="faint">or click the book</span>')}
         ${amount}
         ${field("Expires", sel("hours", expiryOpts))}`;
    return `<form data-form="ticket" class="panel-b ticket">${side}${mode}${body}
      <div class="summary" id="ticket-sum"></div>
      <p class="ticket-note" id="ticket-note" hidden></p>
      <button class="btn block ${t.side}" id="ticket-go">…</button></form>`;
  }

  /** Redraws only the order form (side/mode switches): no refetch, and the typed amount and price survive. */
  function redrawTicket() {
    const f = $("[data-form=ticket]");
    if (!f) return render();
    const keep = { amount: f.amount?.value || "", price: f.price?.value || "" };
    f.outerHTML = ticketHtml();
    const g = $("[data-form=ticket]");
    if (keep.amount) g.amount.value = keep.amount;
    if (keep.price && g.price) g.price.value = keep.price;
    updateTicket();
  }
  let allowanceKey = "";
  function updateTicket() {
    const f = $("[data-form=ticket]");
    const out = $("#ticket-sum");
    const go = $("#ticket-go");
    const note = $("#ticket-note");
    if (!f || !out || !go) return;
    const t = st.ticket;
    const d = decOf(t.quote), q = quoteSym(t.quote), s = sym();
    const amount = parse(f.amount.value);
    const setGo = (label, { disabled = false, connect = false } = {}) => {
      go.textContent = label;
      go.disabled = disabled;
      go.type = connect ? "button" : "submit";
      if (connect) go.dataset.act = "connect"; else delete go.dataset.act;
    };
    note.hidden = true;
    let need = null; // [token, spender amount] the trade must be allowed to spend
    if (t.mode === "market") {
      if (amount <= 0n) {
        const r = route(t.side, t.quote, 1n);
        out.innerHTML = `<div><span>${t.side === "buy" ? "For sale now" : "Wanted now"}</span><b>${tok(r.liquidity, 4)} ${s}</b></div><div><span>Fee</span><b>${(Number(st.cfg.takerFeeBps) / 100).toFixed(2)}%</b></div>`;
      } else {
        const r = route(t.side, t.quote, amount);
        const avg = r.filled ? (r.gross * ONE) / r.filled : 0n;
        out.innerHTML = `<div class="sum-hero"><span>${t.side === "buy" ? "You pay about" : "You get about"}</span><b>${tok(r.total, 6, d)} ${q}</b></div>
          <div><span>${t.side === "buy" ? "You get" : "You sell"}</span><b>${tok(r.filled, 6)} ${s}</b></div>
          <div><span>Average price</span><b>${r.filled ? tok(avg, 6, d) : "—"} ${q}</b></div>
          <div><span>Fee (${(Number(st.cfg.takerFeeBps) / 100).toFixed(2)}%)</span><b>${tok(r.fee, 6, d)} ${q}</b></div>
          ${r.filled < amount ? `<div class="warn"><span>Only ${tok(r.filled, 4)} ${s} is ${t.side === "buy" ? "for sale" : "wanted"} right now.</span></div>` : ""}`;
        need = t.side === "buy" ? [t.quote, r.total] : [st.cfg.contracts.ProofToken, r.filled];
      }
    } else {
      const price = parse(f.price.value, d);
      const total = price > 0n && amount > 0n ? ceilDiv(amount * price, ONE) : 0n;
      out.innerHTML = total
        ? `<div class="sum-hero"><span>${t.side === "buy" ? "You lock now" : "You get when filled"}</span><b>${tok(total, 6, d)} ${q}</b></div>
           <div><span>${t.side === "buy" ? "You get when filled" : "You lock now"}</span><b>${tok(amount, 6)} ${s}</b></div>
           <div><span>Fee</span><b>None for waiting orders</b></div>`
        : `<div><span>Fee</span><b>None for waiting orders</b></div>`;
      if (total) need = t.side === "buy" ? [t.quote, total] : [st.cfg.contracts.ProofToken, amount];
    }
    // button state: always say what happens next, or what is missing
    if (!st.account) return setGo("Connect wallet", { connect: true });
    if (amount <= 0n) return setGo("Enter an amount", { disabled: true });
    if (t.mode === "limit" && parse(f.price.value, d) <= 0n) return setGo("Enter a price", { disabled: true });
    if (t.mode === "market") {
      const r = route(t.side, t.quote, amount);
      if (!r.fills.length) return setGo(t.side === "buy" ? `No ${s} for sale yet` : `No buyers yet`, { disabled: true });
    }
    if (need) {
      const have = balOf(need[0]);
      if (have !== null && have < need[1]) return setGo(`Not enough ${sameAddr(need[0], t.quote) ? q : s}`, { disabled: true });
    }
    setGo(t.mode === "market" ? `${t.side === "buy" ? "Buy" : "Sell"} ${tok(t.side === "buy" ? route(t.side, t.quote, amount).filled : route(t.side, t.quote, amount).filled, 4)} ${s}` : t.side === "buy" ? "Place buy order" : "Place sell order");
    // approval heads-up (async; only when the wallet will ask for an approval first)
    if (need && st.signer !== undefined && st.provider) {
      const key = `${need[0]}:${need[1]}:${st.account}`;
      allowanceKey = key;
      new E.Contract(need[0], ABI.erc20, st.provider).allowance(st.account, st.cfg.contracts.ProofMarket).then((a) => {
        if (allowanceKey !== key || !$("#ticket-note")) return;
        if (a < need[1]) {
          note.textContent = `Your wallet will ask twice: first to approve ${sameAddr(need[0], t.quote) ? q : s}, then to confirm the trade.`;
          note.hidden = false;
        }
      }).catch(() => {});
    }
  }

  async function trade(tab = "proof") {
    if (!st.cfg.contracts.ProofMarket && !st.cfg.contracts.LotMarket) {
      return `${head("Trade", "", "", "Marketplace")}<div class="panel center"><h1 style="font-size:18px">Marketplace not deployed</h1><p>The order book and lot market open with the launch contracts.</p><a class="btn" href="#/">Overview</a></div>`;
    }
    if (st.cfg.marketOpensAt && chainNow() < st.cfg.marketOpensAt) return marketCountdown();
    await Promise.all([loadMarket(), loadBalances()]);
    const quotes = Object.values(st.cfg.quotes || {});
    if (!st.ticket.quote || !quotes.some((x) => sameAddr(x, st.ticket.quote))) st.ticket.quote = quotes[0];
    const tabs = `<div class="tabs"><a href="#/trade" class="${tab === "proof" ? "on" : ""}">${sym()} market</a><a href="#/trade/lots" class="${tab === "lots" ? "on" : ""}">Mining lots</a></div>`;
    const header = head("Trade", "Peer-to-peer and non-custodial: every order settles on-chain, nobody holds your funds.", "", "Marketplace");
    if (tab === "lots") return header + tabs + (await lotsMarket());
    const q = st.ticket.quote;
    const mine = st.market.orders.filter((o) => isMe(o.maker));
    const trades = marketStats(q).trades.slice(0, 25);
    const d = decOf(q);
    return `${header}${tabs}${marketBar(q)}
      <div class="cols wide-left trade-grid">
        <div class="stack">
          ${panel("Order book", bookHtml(q), `<span class="more">${(Number(st.cfg.takerFeeBps) / 100).toFixed(2)}% fee on instant trades</span>`)}
          ${st.account ? panel("Your open orders", table(["Side", ">Price", ">Filled", ">Left", "Expires", ""], mine.map((o) => {
            const amt = BigInt(o.amount || o.remaining), left = BigInt(o.remaining);
            const pct = amt ? Number(((amt - left) * 100n) / amt) : 0;
            return [`<span class="${o.side === "buy" ? "up" : "down"}">${o.side === "buy" ? "Buy" : "Sell"}</span>`, `${tok(o.price, 6, decOf(o.quote))} ${quoteSym(o.quote)}`, `${pct}%`, tok(o.remaining),
              o.expiry ? `<span class="faint">in ${until(o.expiry)}</span>` : '<span class="faint">Never</span>', `<div class="r"><button class="btn xs ghost" data-act="cancelOrder" data-id="${o.id}">Cancel</button></div>`];
          }), "No open orders. Orders you place with Set your price appear here.")) : ""}
        </div>
        <div class="stack trade-side">
          ${panel(null, ticketHtml())}
          ${panel("Recent trades", table([">Price", ">Amount", ">Time"], trades.map((t) =>
            [`<span class="${t.takerSide === "sell" ? "down" : "up"}">${tok((BigInt(t.quoteAmount) * ONE) / BigInt(t.amount), 6, d)}</span>`, tok(t.amount, 4), when(t.ts)]), "No trades yet"))}
        </div>
      </div>`;
  }

  function marketCountdown() {
    const c = st.cfg;
    const at = (t) => new Date(t * 1000).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "UTC" }) + " UTC";
    const days = Math.round((c.marketOpensAt - c.genesis) / 86400);
    return `${head("Trade", "", "", "Marketplace")}
      <section class="panel market-soon">
        <div class="ms-main">
          <span class="label">Marketplace opens in</span>
          ${clockHtml(c.marketOpensAt)}
          <p class="ms-when">${at(c.marketOpensAt)}</p>
        </div>
        <div class="ms-why">
          <h2>Why wait?</h2>
          <p>This site's trading pages open ${days} days after mining starts, so the first rewards spread across many miners before any price forms. The market contracts themselves have no time lock and ${sym()} can be transferred once claimed, so trades may happen elsewhere earlier. Early prices can be thin and volatile.</p>
          <ul>
            <li><b>Mining opens</b><span>${at(c.genesis)}</span></li>
            <li><b>Marketplace opens</b><span>${at(c.marketOpensAt)}</span></li>
          </ul>
          <div class="inline"><a class="btn primary" href="#/mine">Start mining <span class="arrow">→</span></a><a class="btn ghost" href="#/portfolio">Portfolio</a></div>
        </div>
      </section>`;
  }

  async function lotsMarket() {
    const mk = st.market;
    const s = sym();
    const L = BigInt(st.cfg.lotSize);
    const owned = st.account && st.cfg.contracts.MiningLots ? (await api(`lots?owner=${st.account}`)).lots : [];
    st.owned = owned;
    const perProof = (price, quote) => `${tok((BigInt(price) * ONE) / L, 4, decOf(quote))} ${quoteSym(quote)}`;
    const listings = mk.listings.slice().sort((a, b) => (BigInt(a.price) < BigInt(b.price) ? -1 : 1));
    const bids = mk.bids.slice().sort((a, b) => (BigInt(a.price) > BigInt(b.price) ? -1 : 1));
    const bestBid = bids.find((b) => !isMe(b.bidder));
    const fee = BigInt(st.cfg.lotTakerFeeBps || 0);
    const cheapest = listings.find((l) => !isMe(l.seller));
    const wanted = bids.reduce((x, b) => x + Number(b.remaining), 0);
    let h = `<section class="lot-intro">
      <div class="lot-explain"><b>What is a mining lot?</b><p>An NFT worth exactly ${tok(L)} ${s}, fully backed and redeemable any time from Portfolio. Miners receive lots from their rewards, and anyone can trade them here.</p></div>
      <div class="mkt-stats">
        ${mstat("Cheapest lot", cheapest ? `${tok(cheapest.price, 4, decOf(cheapest.quote))} <span class="u">${quoteSym(cheapest.quote)}</span>` : '<span class="faint">—</span>', cheapest ? `${perProof(cheapest.price, cheapest.quote)} per ${s}` : "no listings")}
        ${mstat("Best bid", bestBid ? `${tok(bestBid.price, 4, decOf(bestBid.quote))} <span class="u">${quoteSym(bestBid.quote)}</span>` : '<span class="faint">—</span>', bestBid ? `${perProof(bestBid.price, bestBid.quote)} per ${s}` : "no bids")}
        ${mstat("Lots for sale", listings.length)}
        ${mstat("Lots wanted", wanted)}
      </div></section>`;
    const yours = !st.account ? "" : panel("Your lots", owned.length
      ? `<div class="panel-b">
          <div class="yl-count"><b>${owned.length}</b> lot${owned.length === 1 ? "" : "s"} · ${tok(L * BigInt(owned.length))} ${s}</div>
          ${bestBid ? `<div class="yl-row"><div><b>Sell now</b><span class="muted">Best bid ${tok(bestBid.price, 4, decOf(bestBid.quote))} ${quoteSym(bestBid.quote)} per lot · you get ${tok(BigInt(bestBid.price) - (BigInt(bestBid.price) * fee) / 10000n, 4, decOf(bestBid.quote))} after the fee</span></div>
              <div class="inline"><div class="input compact" style="width:64px"><input data-n="${esc(bestBid.bidId)}" type="number" min="1" max="${Math.min(owned.length, Number(bestBid.remaining))}" value="1" aria-label="Lots to sell"></div>
              <button class="btn sm sell" data-act="sellToBid" data-id="${esc(bestBid.bidId)}" data-price="${esc(bestBid.price)}">Sell</button></div></div>`
            : '<p class="muted yl-none">No bids right now. List a lot below, or redeem it for PROOF in Portfolio.</p>'}
          <form data-form="list" class="yl-list">
            <b>List for sale</b>
            <div class="grid3">${field("Lot", sel("id", owned.map((i) => `<option value="${i}">#${i}</option>`).join("")))}${field("Price per lot", inp("price", 'inputmode="decimal" placeholder="0.0"'))}${field("Currency", sel("quote", quoteOpts(st.ticket.quote)))}</div>
            <div class="inline" style="justify-content:space-between">${field("Expires", sel("hours", expiryOpts))}<button class="btn primary">List lot</button></div>
          </form></div>`
      : `<div class="empty">You don't hold lots yet. Issue them from your rewards in <a href="#/portfolio">Portfolio</a>, or buy one here.</div>`);
    h += `<div class="cols wide-left trade-grid">
      <div class="stack">
        ${panel("For sale", table(["Lot", ">Price", `>Per ${s}`, "Seller", ""], listings.map((l) =>
          [`<a href="#/lot/${esc(l.lotId)}">#${esc(l.lotId)}</a>`, `${tok(l.price, 4, decOf(l.quote))} <span class="faint">${quoteSym(l.quote)}</span>`, `<span class="muted">${perProof(l.price, l.quote)}</span>`, addr(l.seller),
           `<div class="r">${isMe(l.seller) ? `<button class="btn xs ghost" data-act="cancelListing" data-id="${esc(l.lotId)}">Cancel</button>`
             : `<button class="btn xs buy" data-act="buyListing" data-id="${esc(l.lotId)}" data-quote="${esc(l.quote)}" data-price="${esc(l.price)}">Buy</button>`}</div>`]), "No lots for sale right now."),
          `<span class="more">1 lot = ${tok(L)} ${s} · buyers pay +${(st.cfg.lotTakerFeeBps || 0) / 100}% fee</span>`)}
        ${panel("Buy requests", table([">Price / lot", `>Per ${s}`, ">Wanted", "Buyer", ""], bids.map((b) =>
          [`${tok(b.price, 4, decOf(b.quote))} <span class="faint">${quoteSym(b.quote)}</span>`, `<span class="muted">${perProof(b.price, b.quote)}</span>`, esc(b.remaining), addr(b.bidder),
           `<div class="r">${isMe(b.bidder) ? `<button class="btn xs ghost" data-act="cancelBid" data-id="${esc(b.bidId)}">Cancel</button>` : ""}</div>`]), "Nobody is bidding for lots yet."))}
      </div>
      <div class="stack trade-side">
        ${yours}
        ${panel("Bid for lots", `<form data-form="bid" class="panel-b">
          <p class="mode-hint" style="margin-top:0">Offer a price per lot. Anyone holding lots can sell to you instantly.</p>
          <div class="grid2">${field("Price per lot", inp("price", 'inputmode="decimal" placeholder="0.0"'))}${field("Currency", sel("quote", quoteOpts(st.ticket.quote)))}</div>
          <div class="grid2">${field("How many", inp("qty", 'type="number" min="1" step="1" value="1"'))}${field("Expires", sel("hours", expiryOpts))}</div>
          <div class="summary"><div><span>Each lot is worth</span><b>${tok(L)} ${s}</b></div><div><span>Locked until filled or cancelled</span><b>price × quantity</b></div></div>
          <button class="btn block primary">Place bid</button></form>`)}
        ${panel("Recent sales", table(["Lot", ">Price", ">Time"], (mk.lotSales || []).slice(0, 12).map((x) =>
          [`<a href="#/lot/${esc(x.lotId)}">#${esc(x.lotId)}</a>`, `${tok(x.price, 4, decOf(x.quote))} <span class="faint">${quoteSym(x.quote)}</span>`, when(x.ts)]), "No sales yet"))}
      </div>
    </div>`;
    return h;
  }

  // ------------------------------------------------------------------------------------------- portfolio
  async function portfolio() {
    if (!st.account && walletSettling()) return '<div class="skeleton"></div>';
    if (!st.account) {
      return `<div class="panel center"><h1>Portfolio</h1><p>Claim rewards, manage lots and track your orders.</p><button class="btn primary" data-act="connect">Connect wallet</button></div>`;
    }
    const a = st.account;
    const s = sym();
    const hasLots = !!st.cfg.contracts.MiningLots;
    const [m, cl, owned] = await Promise.all([api(`miners/${a}`), api(`claimable/${a}`), hasLots ? api(`lots?owner=${a}`) : Promise.resolve({ lots: [] })]);
    const claimTotal = cl.claimable.reduce((x, c) => x + BigInt(c.estimated), 0n);
    let h = head("Portfolio", `<span class="mono">${esc(a)}</span> ${copyBtn(a)}`, `<a class="btn sm ghost" href="#/miner/${esc(a)}">Activity</a>`, "Account");
    const bnb = (w) => (w == null ? "—" : Number(E.formatEther(BigInt(w))).toLocaleString("en-US", { maximumFractionDigits: 4 }));
    h += `<section class="panel statline">${stat("Wallet", `${tok(m.proofBalance, 2)} <span class="faint">${s}</span>`, `${bnb(m.bnbBalance)} BNB`)}
      ${stat("Claimable", `${tok(claimTotal, 2)} <span class="faint">${s}</span>`, `${cl.claimable.length} epoch${cl.claimable.length === 1 ? "" : "s"}`)}
      ${hasLots ? stat("Entitlement", `${tok(m.lots.entitlement, 2)} <span class="faint">${s}</span>`, "not yet in lots") + stat("Lots", owned.lots.length, `${tok(BigInt(st.cfg.lotSize) * BigInt(owned.lots.length), 2)} ${s}`) : ""}</section>`;
    if (cl.claimable.length) {
      h += `<div class="mt">${panel("Rewards ready", `<div class="panel-b inline" style="justify-content:space-between">
        <span class="muted">${cl.claimable.length} settled epoch${cl.claimable.length === 1 ? "" : "s"} · ~${tok(claimTotal, 4)} ${s}${st.cfg.miningFeeBps ? ` after the ${st.cfg.miningFeeBps / 100}% mining fee` : ""}</span>
        <button class="btn primary" data-act="claim" data-epochs="${esc(cl.claimable.map((c) => c.epoch).join(","))}">Claim</button></div>`)}</div>`;
    }
    const live = BigInt(m.stats?.inProgress || "0");
    if (live > 0n) {
      h += `<div class="mt">${panel("Mining now", `<div class="panel-b inline" style="justify-content:space-between">
        <span class="muted">About <b style="color:var(--text)">${tok(live, 2)} ${s}</b> from epoch ${esc(m.stats.currentEpoch)} so far. It becomes claimable when the epoch ends, plus the 10-minute grace.</span>
        <a class="btn sm ghost" href="#/miner/${esc(a)}">Live dashboard</a></div>`)}</div>`;
    }
    const rigs = m.stats?.rigs || [];
    const gasKey = `pm.gas.${a.toLowerCase()}`;
    let mine = [];
    try { mine = JSON.parse(localStorage.getItem(gasKey) || "[]").filter((x) => E.isAddress(x)); } catch { mine = []; }
    const extra = (await Promise.all(mine.filter((x) => !rigs.some((r) => r.address.toLowerCase() === x.toLowerCase()))
      .map((x) => api(`balance/${x}`).then((b) => ({ ...b, manual: true })).catch(() => null)))).filter(Boolean);
    const LOW = 15;  // proofs of gas left before we warn
    const gasRows = [...rigs, ...extra].map((r) => {
      const empty = r.bnbBalance != null && BigInt(r.bnbBalance) === 0n;
      const low = !empty && r.proofsLeft != null && r.proofsLeft < LOW;
      const status = empty ? '<span class="tag bad">Needs BNB</span>' : low ? '<span class="tag warn">Low gas</span>'
        : r.active ? '<span class="tag live"><span class="dot live"></span>mining</span>'
        : r.registered && !r.proofs ? '<span class="tag">starting</span>' : r.manual ? '<span class="tag">added by you</span>' : '<span class="tag">idle</span>';
      return [`<span class="mono gas-addr">${esc(r.address)}</span> ${copyBtn(r.address)}${explorerBase() ? ` <a class="icon-btn" href="${explorerBase()}/address/${esc(r.address)}" target="_blank" rel="noopener" title="View on explorer">${ICON.ext}</a>` : ""}`,
        bnb(r.bnbBalance), r.proofsLeft == null ? "—" : Number(r.proofsLeft).toLocaleString("en-US"), status,
        `<div class="inline" style="justify-content:flex-end;gap:6px"><form data-form="refill" data-to="${esc(r.address)}" class="inline" style="gap:6px"><div class="input" style="width:88px;height:30px"><input name="amount" inputmode="decimal" value="0.005" aria-label="BNB to send"></div><button class="btn xs${empty || low ? " primary" : ""}">Refill</button></form>${r.manual ? `<button class="btn xs ghost" data-act="gasRemove" data-to="${esc(r.address)}" title="Stop tracking">✕</button>` : ""}</div>`];
    });
    h += `<div class="mt">${panel("Gas wallets", `${gasRows.length
        ? table(["Miner gas wallet", ">BNB", ">≈ Proofs left", "Status", ""], gasRows)
        : `<div class="empty">No gas wallet yet. Start the miner (1.0.5 or later links its gas wallet here automatically), or add it below.</div>`}
      <form data-form="gasAdd" class="inline panel-b" style="border-top:1px solid var(--line-soft)"><div class="input" style="flex:1;min-width:220px;height:34px"><input name="addr" placeholder="Track a gas wallet: 0x… (shown in the miner window)" spellcheck="false" autocomplete="off" aria-label="Gas wallet address"></div><button class="btn">Add</button></form>`,
      '<span class="more">Pays network fees for proofs and claims · rewards never go there</span>')}</div>`;
    if (hasLots) {
      const L = BigInt(st.cfg.lotSize);
      const ent = BigInt(m.lots.entitlement);
      const n = ent / L;
      const pct = Number(((ent % L) * 100n) / L);
      h += `<div class="mt">${panel("Mining lots", `<div class="panel-b">
        <div class="inline" style="justify-content:space-between">
          <div><div style="font-weight:600">${n > 0n ? `${n} lot${n === 1n ? "" : "s"} ready to issue` : "Next lot"}</div>
            <div class="muted" style="font-size:12px">${tok(ent % L, 4)} / ${tok(L)} ${s}</div></div>
          <form data-form="issue" class="inline"><div class="input" style="width:84px;height:34px"><input name="n" type="number" min="1" value="${n > 0n ? n : 1}"></div>
            <button class="btn primary"${n > 0n ? "" : " disabled"}>Issue</button></form>
        </div>
        <div class="meter"><i style="width:${n > 0n ? 100 : pct}%"></i></div>
        <form data-form="withdraw" class="inline mt"><div class="input" style="flex:1;min-width:160px;height:34px"><input name="amount" inputmode="decimal" placeholder="Withdraw ${s}"><button type="button" class="linkish" data-max="${esc(E.formatUnits(ent))}">Max</button></div>
          <button class="btn"${ent > 0n ? "" : " disabled"}>Withdraw</button></form></div>
        ${owned.lots.length ? `<div class="panel-b" style="border-top:1px solid var(--line-soft)"><div class="lots">${owned.lots.map((id) => lotCard(id)).join("")}</div></div>` : ""}`,
        `<span class="more">1 lot = ${tok(L)} ${s}</span>`)}</div>`;
    }
    return h;
  }
  function lotCard(id) {
    const sending = st.sendLot === id;
    return `<div class="lot"><div class="top"><a class="id" href="#/lot/${id}">#${id}</a><span class="faint" style="font-size:12px">${tok(st.cfg.lotSize)} ${sym()}</span></div>
      ${sending
        ? `<form data-form="send" data-id="${id}" class="stack" style="gap:6px"><div class="input" style="height:30px"><input name="to" placeholder="0x… recipient" spellcheck="false" autocomplete="off"></div>
           <div class="acts"><button class="btn xs primary">Send</button><button type="button" class="btn xs ghost" data-act="sendClose">Cancel</button></div></form>`
        : `<div class="acts"><button class="btn xs" data-act="redeem" data-id="${id}">Redeem</button><button class="btn xs ghost" data-act="sendOpen" data-id="${id}">Send</button></div>`}</div>`;
  }

  // ---------------------------------------------------------------------------------------- X tasks
  // The download and the command line unlock after four steps on X. X offers no way to check them without its
  // paid API, so opening a step counts as done (remembered in this browser). The GitHub release stays public.
  const XT = { handle: "Proofmintio", tweet: "2130875994856628643" };
  const X_TASKS = [
    ["follow", "Follow @Proofmintio", "Follow", `https://x.com/intent/follow?screen_name=${XT.handle}`],
    ["like", "Like the launch post", "Like", `https://x.com/intent/like?tweet_id=${XT.tweet}`],
    ["repost", "Repost it", "Repost", `https://x.com/intent/retweet?tweet_id=${XT.tweet}`],
    ["reply", "Reply to it", "Reply", `https://x.com/intent/tweet?in_reply_to=${XT.tweet}&text=${encodeURIComponent("Mining $PROOF with my GPU")}`],
  ];
  const xMem = new Set();
  const xDone = () => {
    try { JSON.parse(localStorage.getItem("pm.xtasks") || "[]").forEach((k) => xMem.add(k)); } catch {}
    return xMem;
  };
  const xMark = (k) => {
    const d = xDone().add(k);
    try { localStorage.setItem("pm.xtasks", JSON.stringify([...d])); } catch {}
  };
  const xOpen = () => X_TASKS.every(([k]) => xDone().has(k));
  const dlButton = () => `<a class="btn primary lg block" href="${REL.zip}" download>Download for Windows <span class="arrow">↓</span></a>`;
  const xGate = () => {
    if (xOpen()) return dlButton();
    const d = xDone(), n = X_TASKS.filter(([k]) => d.has(k)).length;
    return `<div class="xtasks"><div class="xt-h"><b>Join ProofMint on X to unlock the download</b><span class="faint mono">${n}/${X_TASKS.length}</span></div>
      ${X_TASKS.map(([k, label, btn, href]) => `<div class="xt${d.has(k) ? " done" : ""}"><span class="xt-c">${d.has(k) ? "✓" : ""}</span><span class="xt-l">${label}</span>
        <a class="btn xs${d.has(k) ? " ghost" : " primary"}" href="${esc(href)}" target="_blank" rel="noopener" data-xtask="${k}">${d.has(k) ? "Done" : btn}</a></div>`).join("")}
      <button class="btn primary lg block" disabled>Download for Windows <span class="arrow">↓</span></button></div>`;
  };
  let xCmdFull = "";
  const xCmd = () => xOpen() ? xCmdFull : `<p class="xt-lock">Complete the four steps on X to show the command.</p>`;
  const xRefresh = () => {
    const g = $("#xgate"), c = $("#xcmd");
    if (g) g.innerHTML = xGate();
    if (c) c.innerHTML = xCmd();
  };

  // ------------------------------------------------------------------------------------------- mine
  const TUTORIAL = { src: "media/tutorial.mp4?v=106", poster: "media/tutorial-poster.jpg?v=106", caption: "Download, payout address, gas wallet, mining and automatic claims · 1 min" };
  const REL = {
    version: "1.0.6", size: "32.8 MB",
    zip: "https://github.com/derivativescalculation/Proofmint/releases/download/v1.0.6/ProofMint-Miner-1.0.6-windows-x64.zip",
    sums: "https://github.com/derivativescalculation/Proofmint/releases/download/v1.0.6/SHA256SUMS.txt",
    page: "https://github.com/derivativescalculation/Proofmint/releases/tag/v1.0.6",
    repo: "https://github.com/derivativescalculation/Proofmint",
    guide: "https://github.com/derivativescalculation/Proofmint/blob/main/docs/MINING.md",
    sha256: "309772425f80f7ab49ff58916751af3bbc95d7c71b4b3307d9b89077a091e419",
  };
  const FAQ = (c) => [
    ["When does mining start?", `${new Date(c.genesis * 1000).toUTCString().replace("GMT", "UTC")}. Start the miner any time before; it waits and begins by itself.`],
    ["How much do I earn?", `Each hour's reward is shared by everyone mining, in proportion to verified work: ${emissionRule(c)}. Miners receive ${c.miningFeeBps ? 100 - c.miningFeeBps / 100 : 100}%. Nothing is guaranteed; use the estimate above.`],
    ["Do I need BNB?", "A little in the miner's gas wallet: about 0.00006 BNB per proof and 0.00002 BNB per claim. Your payout wallet needs a little BNB only when you withdraw, issue lots or trade (about $0.01 each)."],
    ["Where do rewards go?", "They are credited to your payout address on the ProofMint contracts; the miner claims them every few hours. On Portfolio, connect that wallet and withdraw them as PROOF or issue mining lots (NFTs worth 10 PROOF each). Only the payout address can move them, so it must be a wallet you can sign with, not an exchange deposit address."],
    ["Is this BNB mining?", "No. ProofMint is its own proof-of-work competition. BNB Chain's consensus is unchanged; a contract on BNB Smart Chain verifies your GPU's proofs and pays PROOF."],
    ["When can I trade?", c.marketOpensAt ? `The marketplace opens ${new Date(c.marketOpensAt * 1000).toUTCString().replace("GMT", "UTC")}, a week after mining starts.` : "Now, on the Trade page."],
    ["Which GPUs work?", "Tested: NVIDIA GTX 1660 SUPER on Windows. Expected to work but untested: other NVIDIA, AMD and Intel GPUs with OpenCL and 4 GB or more, multi-GPU rigs and Linux. The miner checks its GPU results against a CPU reference every epoch and stops if they don't match."],
    ["My antivirus warns about the miner", "The build is not code-signed yet, and GPU miners are often flagged. The source is public; check the download's SHA-256 against the release."],
    ["Is the gas wallet safe?", "Its private key is stored unencrypted in proofminer-gas-wallet.env next to the program and is never sent anywhere. Anyone with that file can spend its BNB, so keep only a little BNB there, never share the file, and use one gas wallet per PC. Rewards never go to it."],
  ];

  async function mine() {
    const c = st.cfg;
    const code = (txt) => `<pre class="code">${txt}${copyBtn(txt.replace(/<[^>]+>/g, "").replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"'))}</pre>`;
    const ext = (href, label) => `<a href="${href}" target="_blank" rel="noopener">${label} <span class="arrow">↗</span></a>`;
    const opens = c.genesis > chainNow() ? `Mining opens ${new Date(c.genesis * 1000).toUTCString().slice(5, 22)} UTC.` : "Mining is live.";
    const win = `$ProgressPreference = "SilentlyContinue"
iwr ${REL.zip} -OutFile ProofMint-Miner.zip
if ((Get-FileHash ProofMint-Miner.zip).Hash -ne "${REL.sha256.toUpperCase()}") { throw "checksum mismatch" }
Expand-Archive ProofMint-Miner.zip -DestinationPath . -Force
.\\ProofMint-Miner\\ProofMint-Miner.exe`;
    const lin = `git clone ${REL.repo} && cd Proofmint
python3 -m venv .venv && . .venv/bin/activate
pip install -r miner/requirements.txt
export PYTHONPATH="$PWD:$PWD/miner"
python -m proofminer selftest    <span class="c"># GPU must match the reference</span>
python -m proofminer.app         <span class="c"># same setup as the Windows app</span>`;
    xCmdFull = `<div class="cmd">
            <input type="radio" name="cmdos" id="cmd-win" checked><label for="cmd-win">Windows · PowerShell</label>
            <input type="radio" name="cmdos" id="cmd-lin"><label for="cmd-lin">Linux · from source</label>
            <div class="cmd-win">${code(win)}<p class="faint">Downloads from GitHub, checks the SHA-256, unzips and starts the miner.</p></div>
            <div class="cmd-lin">${code(lin)}<p class="faint">Linux runs from source and has not been tested on Linux hardware yet.</p></div>
          </div>`;
    const cmdPanel = `${panel("Command line", `<div class="panel-b" id="xcmd">${xCmd()}</div>`, '<span class="faint" style="font-size:12.5px">No browser download needed</span>')}`;
    return `${head(`Mine ${sym()}`, `Your GPU, every proof verified on-chain. ${opens}`, "", "Get started")}
      ${c.notice ? `<div class="panel panel-b mt" style="margin:-4px 0 16px;color:var(--warn);font-size:13px">${esc(c.notice)} Mining this deployment costs gas and earns no reward of value.</div>` : ""}
      <div class="mine-hero">
        <section class="dl-card">
          <div class="dl-meta"><span class="tag">Windows 10 / 11 · x64</span><span class="faint mono">v${REL.version} · ${REL.size}</span></div>
          <h2>ProofMint Miner</h2>
          <p>One file. No setup tools. Needs a GPU with 4 GB+ memory. Tested on an NVIDIA GTX 1660 SUPER; also runs on an RTX 3050 Laptop GPU (4 GB).</p>
          <div id="xgate">${xGate()}</div>
          <div class="dl-links">${ext(REL.page, "Release notes")}${ext(REL.repo, "Source code")}${ext(REL.guide, "Full guide")}</div>
          <div class="sha"><span>SHA-256</span><code title="${REL.sha256}">${REL.sha256.slice(0, 12)}…${REL.sha256.slice(-8)}</code>${copyBtn(REL.sha256)}</div>
        </section>
        ${TUTORIAL ? `<section class="video-card">
          <video controls playsinline preload="metadata" poster="${TUTORIAL.poster}"><source src="${TUTORIAL.src}" type="video/mp4"></video>
          <div class="video-cap"><b>Setup walkthrough</b><span class="faint">${TUTORIAL.caption}</span></div>
        </section>` : `<div class="cmd-side">${cmdPanel}</div>`}
      </div>
      ${TUTORIAL ? `<div class="mt">${cmdPanel}</div>` : ""}
      <div class="steps3">
        <div><b>1</b><h3>Run the miner</h3><p>Unzip and open ProofMint-Miner.exe.</p></div>
        <div><b>2</b><h3>Paste your payout address</h3><p>A wallet you control (MetaMask, Trust…), never an exchange address. Rewards are credited to it.</p></div>
        <div><b>3</b><h3>Fund the gas wallet</h3><p>Send about 0.005 BNB to the address it shows. Mining and claims then run by themselves.</p></div>
      </div>
      <div class="cols mt">
        ${panel("Estimate", `<form data-form="profit" class="panel-b">
            <div class="grid2">${field("Hashrate", inp("hashrate_mhs", 'inputmode="decimal" type="number" min="0" step="any" value="45" required', "MH/s"))}${field(`${sym()} price`, inp("proof_usd", 'inputmode="decimal" type="number" min="0" step="any" value="0"', "$"))}</div>
            <input type="hidden" name="power_w" value="0"><input type="hidden" name="kwh_usd" value="0">
            <div class="grid2">${field("BNB price", inp("bnb_usd", 'inputmode="decimal" type="number" min="0" step="any" value="600"', "$"))}${field("Proofs per epoch", inp("submissions_per_epoch", 'inputmode="decimal" type="number" min="1" step="1" value="2"', "tx"), '<span class="faint">fewer = less gas</span>')}</div>
            <div class="summary" id="profit"></div><button class="btn block">Estimate</button></form>`)}
        ${panel("Questions", `<div class="panel-b faq">${FAQ(c).map(([q, a]) => `<details><summary>${q}</summary><p>${a}</p></details>`).join("")}
            <form data-form="assist" class="ask"><div class="inline"><div class="input" style="flex:1"><input name="question" aria-label="Ask the mining assistant" placeholder="Still stuck? Ask about your setup or an error (never paste keys)" autocomplete="off"></div><button class="btn">Ask</button></div><div id="assist"></div></form></div>`)}
      </div>`;
  }

  async function risks() {
    const li = (t, d) => `<div class="step"><b>·</b><div><h3>${t}</h3><p>${d}</p></div></div>`;
    return `${head("Risks", "Read before you mine or trade")}
      ${panel(null, `<div class="panel-b steps">
        ${li("Smart contracts", "The contracts are immutable and have no admin keys, so nobody can change, pause or upgrade them. That includes fixing a bug. They are open source and source-verified, and they have been tested extensively. They have not had an external security audit.")}
        ${li("Retired deployments", `Earlier deployments were retired before launch and still exist on-chain, including tokens also named ${sym()}. Only the token listed in this site's Contracts table is ProofMint ${sym()}.`)}
        ${li("Mining costs", "Mining uses electricity and pays BNB gas for every proof. Rewards depend on total network hashrate and are not guaranteed to cover costs. Estimates on this site are not promises.")}
        ${li("Market value and liquidity", `${sym()} and mining lots have no guaranteed price. Trading is peer to peer with no market maker: there may be no buyer or seller at any price. Lots can trade above or below their ${sym()} value.`)}
        ${li("Miner software", "The Windows miner is open source but not code-signed. It has been tested on an NVIDIA GTX 1660 SUPER; other GPUs, multi-GPU rigs and Linux are untested.")}
        ${li("Gas wallet", "The miner keeps its gas wallet's private key in a plain file next to the program. Anyone with that file can spend its BNB. Keep only a little BNB there and never share the file.")}
        ${li("Payout wallet", "Use a wallet you control and can sign with, never an exchange deposit address. Rewards are credited to that address on the contracts and can only be moved by it.")}
        ${li("Fee wallet", "The 2% mining fee is minted to a single team-controlled wallet, not to the timelocked Treasury contract.")}
        ${li("Treasury", "The Treasury contract that collects marketplace fees is controlled by the team wallet, with a 48-hour delay on every withdrawal.")}
        ${li("Your keys", "Connecting a wallet only shares your address, and every transaction asks you first. Never share your seed phrase or private key with anyone, including this site and its assistant.")}
      </div>`)}`;
  }

  // ------------------------------------------------------------------------------------------- actions
  const actions = {
    connect,
    gasRemove(el) {
      const key = `pm.gas.${st.account.toLowerCase()}`;
      try {
        localStorage.setItem(key, JSON.stringify(JSON.parse(localStorage.getItem(key) || "[]").filter((y) => y.toLowerCase() !== el.dataset.to.toLowerCase())));
      } catch { /* nothing saved */ }
      render();
      return "stay";
    },
    async claim(el) { await send("Claim", () => C("ProofMining", "mining").claimMany(el.dataset.epochs.split(",").map(BigInt), st.account)); },
    async redeem(el) { await send(`Redeem lot #${el.dataset.id}`, () => C("MiningLots", "lots").redeem(BigInt(el.dataset.id))); },
    sendOpen(el) { st.sendLot = Number(el.dataset.id); render(); return "stay"; },
    sendClose() { st.sendLot = null; render(); return "stay"; },
    async cancelOrder(el) { await send("Cancel order", () => C("ProofMarket", "market").cancel(BigInt(el.dataset.id))); },
    async cancelListing(el) { await send(`Cancel listing #${el.dataset.id}`, () => C("LotMarket", "lotMarket").cancelListing(BigInt(el.dataset.id))); },
    async cancelBid(el) { await send("Cancel bid", () => C("LotMarket", "lotMarket").cancelBid(BigInt(el.dataset.id))); },
    async buyListing(el) {
      const price = BigInt(el.dataset.price);
      const max = price + (price * BigInt(st.cfg.lotTakerFeeBps || 0)) / 10000n;
      await needWallet();
      await allow(el.dataset.quote, st.cfg.contracts.LotMarket, max, quoteSym(el.dataset.quote));
      await send(`Buy lot #${el.dataset.id}`, () => C("LotMarket", "lotMarket").buyListing(BigInt(el.dataset.id), max, deadline()));
    },
    async sellToBid(el) {
      const n = Math.max(1, parseInt($(`[data-n="${el.dataset.id}"]`)?.value || "1", 10));
      const ids = (st.owned || []).slice(0, n).map(BigInt);
      if (ids.length < n) throw new Error(`You hold ${ids.length} lot${ids.length === 1 ? "" : "s"}`);
      const price = BigInt(el.dataset.price);
      const min = price - (price * BigInt(st.cfg.lotTakerFeeBps || 0)) / 10000n;
      await needWallet();
      for (const id of ids) await approveLot(id);
      await send(`Sell ${n} lot${n === 1 ? "" : "s"}`, () => C("LotMarket", "lotMarket").sellToBid(BigInt(el.dataset.id), ids, min, deadline()));
    },
  };

  const forms = {
    async ticket(f) {
      const t = st.ticket;
      const amount = parse(f.amount.value);
      if (amount <= 0n) throw new Error("Enter an amount");
      await needWallet();
      const m = C("ProofMarket", "market");
      const mk = st.cfg.contracts.ProofMarket;
      if (t.mode === "market") {
        const r = route(t.side, t.quote, amount);
        if (!r.fills.length) throw new Error("No matching orders");
        if (t.side === "buy") {
          await allow(t.quote, mk, r.total, quoteSym(t.quote));
          await send(`Buy ${tok(r.filled)} ${st.cfg.symbol}`, () => m.buy(t.quote, r.fills.map((x) => x.id), r.fills.map((x) => x.amt), r.total, deadline()));
        } else {
          await allow(st.cfg.contracts.ProofToken, mk, r.filled, st.cfg.symbol);
          await send(`Sell ${tok(r.filled)} ${st.cfg.symbol}`, () => m.sell(t.quote, r.fills.map((x) => x.id), r.fills.map((x) => x.amt), r.total, deadline()));
        }
      } else {
        const price = parse(f.price.value, decOf(t.quote));
        if (price <= 0n) throw new Error("Enter a price");
        const exp = expiryFrom(f.hours.value);
        if (t.side === "sell") {
          await allow(st.cfg.contracts.ProofToken, mk, amount, st.cfg.symbol);
          await send("Place ask", () => m.placeSell(t.quote, price, amount, exp));
        } else {
          await allow(t.quote, mk, ceilDiv(amount * price, ONE), quoteSym(t.quote));
          await send("Place bid", () => m.placeBuy(t.quote, price, amount, exp));
        }
      }
    },
    async issue(f) { await send("Issue lots", () => C("MiningLots", "lots").issueLots(BigInt(f.n.value || "1"))); },
    gasAdd(f) {
      const x = f.addr.value.trim();
      if (!E.isAddress(x)) throw new Error("Enter a valid 0x address");
      if (st.account && x.toLowerCase() === st.account.toLowerCase()) throw new Error("That's your payout wallet, not a gas wallet");
      const key = `pm.gas.${st.account.toLowerCase()}`;
      try {
        const list = JSON.parse(localStorage.getItem(key) || "[]");
        if (!list.some((y) => y.toLowerCase() === x.toLowerCase())) list.push(E.getAddress(x));
        localStorage.setItem(key, JSON.stringify(list.slice(-20)));
      } catch { throw new Error("This browser blocks saving; the address can't be remembered"); }
      render();
      return "stay";
    },
    async refill(f) {
      const to = f.dataset.to;
      const value = parse(f.amount.value);
      if (!E.isAddress(to)) throw new Error("Unknown gas wallet");
      if (value <= 0n) throw new Error("Enter a BNB amount");
      if (value > E.parseEther("1")) throw new Error("That's more than a gas wallet needs (keep it under 1 BNB)");
      await send(`Refill gas ${short(to)}`, () => st.signer.sendTransaction({ to: E.getAddress(to), value }));
    },
    async withdraw(f) {
      const amount = parse(f.amount.value);
      if (amount <= 0n) throw new Error("Enter an amount");
      await send("Withdraw", () => C("MiningLots", "lots").withdraw(amount, st.account));
    },
    async send(f) {
      const to = f.to.value.trim();
      if (!E.isAddress(to)) throw new Error("Enter a valid address");
      const id = BigInt(f.dataset.id);
      await send(`Send lot #${id}`, () => C("MiningLots", "lots").transferFrom(st.account, E.getAddress(to), id));
      st.sendLot = null;
    },
    async list(f) {
      const id = BigInt(f.id.value);
      const price = parse(f.price.value, decOf(f.quote.value));
      if (price <= 0n) throw new Error("Enter a price");
      await needWallet();
      await approveLot(id);
      await send(`List lot #${id}`, () => C("LotMarket", "lotMarket").list(id, f.quote.value, price, expiryFrom(f.hours.value)));
    },
    async bid(f) {
      const price = parse(f.price.value, decOf(f.quote.value));
      const qty = BigInt(f.qty.value || "1");
      if (price <= 0n || qty <= 0n) throw new Error("Enter a price and quantity");
      await needWallet();
      await allow(f.quote.value, st.cfg.contracts.LotMarket, price * qty, quoteSym(f.quote.value));
      await send("Place bid", () => C("LotMarket", "lotMarket").placeBid(f.quote.value, price, qty, expiryFrom(f.hours.value)));
    },
    async profit(f) {
      const p = await api(`profitability?${new URLSearchParams(new FormData(f))}`);
      const usd = (v) => `${v < 0 ? "−" : ""}$${Math.abs(Number(v)).toLocaleString("en-US", { maximumFractionDigits: 2 })}`;
      const perProof = (v) => (!v ? "—" : v < 1e-6 ? "< $0.000001" : `$${Number(Number(v).toPrecision(2)).toLocaleString("en-US", { maximumSignificantDigits: 2 })}`);
      const price = Number(f.proof_usd.value) || 0;
      const cost = p.gas_usd_per_day; // on-chain costs only; electricity is the miner's own business
      const caveat = `<div class="muted" style="display:block;font-size:12px">${esc(p.assumptions || "Excludes electricity and hardware. Assumes today's network hashrate and gas price. Not guaranteed.")}</div>`;
      if (p.estimate_available === false) {
        const ex = p.example || {};
        $("#profit").innerHTML = `<div class="est-hero"><span>No network data yet</span>
            <b style="font-size:18px">Your share = your hashrate ÷ network hashrate</b></div>
          ${ex.network_hashrate ? `<div><span>Example: network at ${hs(ex.network_hashrate).replace(/<[^>]+>/g, "")}</span><b>${Number(ex.proof_per_day || 0).toLocaleString("en-US", { maximumFractionDigits: 1 })} ${sym()} / day</b></div>
          <div><span>Your share in that example</span><b>${(Number(ex.share_of_network || 0) * 100).toFixed(2)}%</b></div>` : ""}
          <div><span>Gas for proofs / day</span><b>${usd(p.gas_usd_per_day)}</b></div>${caveat}`;
        return "stay";
      }
      $("#profit").innerHTML = `<div class="est-hero"><span>You'd mine</span>
          <b>${Number(p.proof_per_day).toLocaleString("en-US", { maximumFractionDigits: p.proof_per_day < 10 ? 4 : 0 })} ${sym()}</b>
          <span>per day${p.mining_fee_bps ? `, after the ${p.mining_fee_bps / 100}% fee` : ""}</span></div>
        <div><span>Gas per ${sym()} mined</span><b>${perProof(p.break_even_proof_usd)}</b></div>
        <div><span>Gas for proofs / day</span><b>${usd(cost)}</b></div>
        <div class="est-sub"><span>claiming rewards: about $0.01 per claim, any time</span></div>
        ${price > 0
          ? `<div><span>Value / day</span><b>${usd(p.revenue_usd_per_day)}</b></div>
             <div><span>Profit / day, before electricity</span><b class="${p.profit_usd_per_day >= 0 ? "up" : "down"}">${usd(p.profit_usd_per_day)}</b></div>`
          : `<div class="muted" style="display:block">Enter a ${sym()} price to see profit.</div>`}
        ${caveat}`;
      return "stay";
    },
    async assist(f) {
      const q = f.question.value.trim();
      if (!q) return "stay";
      $("#assist").innerHTML = '<div class="answer faint">…</div>';
      const r = await api("assist", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question: q.slice(0, 4000) }) });
      $("#assist").innerHTML = `<div class="answer">${esc(r.answer)}</div>`;
      return "stay";
    },
  };

  // ------------------------------------------------------------------------------------------- router
  const routes = [
    [/^$/, overview], [/^explorer(?:\/(proofs|miners))?$/, explorer], [/^epoch\/(\d+)$/, epochPage], [/^miner\/(0x[0-9a-fA-F]{40})(?:\/(proofs|payouts|lots))?$/, minerPage],
    [/^lot\/(\d+)$/, lotPage], [/^trade(?:\/(lots))?$/, trade], [/^portfolio$/, portfolio], [/^mine$/, mine], [/^risks$/, risks],
    [/^market$/, () => { location.hash = "#/trade"; return ""; }], [/^account$/, () => { location.hash = "#/portfolio"; return ""; }],
  ];
  let seq = 0;
  async function render() {
    const path = location.hash.replace(/^#\/?/, "");
    const my = ++seq;
    const top = path.split("/")[0];
    $$("#nav a").forEach((a) => {
      const p = a.getAttribute("href").replace(/^#\/?/, "");
      a.classList.toggle("on", p === top || (top === "epoch" && p === "explorer") || (top === "miner" && p === "explorer") || (top === "lot" && p === "explorer"));
    });
    // Account-dependent pages wait for the wallet's automatic reconnect instead of flashing a disconnected state.
    if ((top === "portfolio" || top === "trade") && walletSettling()) {
      if (my === seq) view.innerHTML = '<div class="skeleton"></div>';
      return;
    }
    const hit = routes.find(([re]) => re.test(path));
    try {
      const html = hit ? await hit[1](...path.match(hit[0]).slice(1).filter((x) => x !== undefined)) : `<div class="panel center"><h1>Not found</h1><p>That page does not exist.</p><a class="btn" href="#/">Overview</a></div>`;
      if (my === seq && html) { view.innerHTML = html; tick(); updateTicket(); }
    } catch (e) {
      if (my === seq) view.innerHTML = `<div class="panel center"><h1>Unavailable</h1><p>${esc(e.message || e)}</p><a class="btn" href="#/">Overview</a></div>`;
    }
  }

  function tick() {
    const now = chainNow();
    $$("[data-clock]").forEach((el) => {
      const left = Math.max(0, Math.floor(Number(el.dataset.clock) - now));
      const hasDays = !!el.querySelector('[data-u="d"]');
      const parts = { d: Math.floor(left / 86400), h: Math.floor((hasDays ? left % 86400 : left) / 3600), m: Math.floor((left % 3600) / 60), s: left % 60 };
      el.querySelectorAll("[data-u]").forEach((n) => { n.textContent = String(parts[n.dataset.u]).padStart(2, "0"); });
      if (left <= 0 && location.hash.replace(/^#\/?/, "").startsWith("trade") && !tick.pendingMarket) { tick.pendingMarket = true; setTimeout(() => { tick.pendingMarket = false; render(); }, 2000); }
      if (left <= 0 && location.hash.replace(/^#\/?/, "") === "" && !tick.pending) { tick.pending = true; setTimeout(() => { tick.pending = false; render(); }, 4000); }
    });
    $$("[data-until]").forEach((el) => {
      const left = Number(el.dataset.until) - now;
      el.textContent = mmss(left);
      if (left <= 0 && location.hash.replace(/^#\/?/, "") === "" && !tick.pending) { tick.pending = true; setTimeout(() => { tick.pending = false; render(); }, 4000); }
    });
    $$("[data-from]").forEach((el) => { el.style.width = `${Math.min(100, Math.max(0, ((now - Number(el.dataset.from)) / Number(el.dataset.len)) * 100))}%`; });
  }
  async function refreshChip() {
    try {
      const n = await api("network");
      st.net = n;
      st.skew = n.chainTime - Date.now() / 1000;
      const chip = $("#chip");
      chip.hidden = false;
      chip.querySelector(".dot").className = `dot${n.started ? "" : " off"}`;
      const name = { 56: "BNB Chain", 97: "BSC Testnet" }[st.cfg.chainId] || `Chain ${st.cfg.chainId}`;
      chip.querySelector("span").textContent = n.currentEpoch === null ? name : `${name} · Epoch ${n.currentEpoch.toLocaleString("en-US")}`;
    } catch { /* keep last */ }
  }

  // ------------------------------------------------------------------------------------------- events
  // Re-render unless the user is typing in the page (keeps half-filled forms intact).
  function softRender() { const a = document.activeElement; if (!(a && view.contains(a) && /INPUT|SELECT|TEXTAREA/.test(a.tagName))) render(); }
  async function runGuarded(el, fn) {
    if (el) el.disabled = true;
    try {
      const r = await fn();
      if (r !== "stay") {
        render();
        // The indexer serves finalized blocks only; refresh again once the new state has been indexed.
        setTimeout(softRender, 4000);
        setTimeout(softRender, 12000);
      }
    } catch (e) {
      if (!e.reported) toast(esc(reason(e)), "err", 7000);
    } finally {
      if (el) el.disabled = false;
    }
  }
  document.addEventListener("click", (ev) => {
    const xt = ev.target.closest("[data-xtask]");
    if (xt) { xMark(xt.dataset.xtask); setTimeout(xRefresh, 400); return; }  // the link itself opens X
    const c = ev.target.closest("[data-copy]");
    if (c) {
      ev.preventDefault();
      navigator.clipboard?.writeText(c.dataset.copy).then(() => toast("Copied", "ok", 1500), () => {});
      return;
    }
    const qt = ev.target.closest("[data-quote-tab]");
    if (qt) { st.ticket.quote = qt.dataset.quoteTab; render(); return; }
    const tk = ev.target.closest("[data-ticket]");
    if (tk && tk.tagName === "BUTTON") {
      st.ticket[tk.dataset.ticket] = tk.dataset.v;
      redrawTicket();
      return;
    }
    const lt = ev.target.closest("[data-lt]");
    if (lt) { st.lotTicket = lt.dataset.lt; render(); return; }
    const mx = ev.target.closest("[data-max]");
    if (mx) { mx.closest("form").amount.value = mx.dataset.max; return; }
    const row = ev.target.closest(".book tbody tr[data-price]");
    if (row) {
      if (st.ticket.mode !== "limit") { st.ticket.mode = "limit"; st.ticket.side = row.classList.contains("ask") ? "buy" : "sell"; redrawTicket(); }
      const f = $("[data-form=ticket]");
      if (f) { f.price.value = row.dataset.price; updateTicket(); }
      return;
    }
    const el = ev.target.closest("[data-act]");
    if (!el || !actions[el.dataset.act]) return;
    ev.preventDefault();
    runGuarded(el, () => actions[el.dataset.act](el));
  });
  document.addEventListener("change", (ev) => {
    if (ev.target.matches("select[data-ticket=quote]")) { st.ticket.quote = ev.target.value; render(); }
  });
  document.addEventListener("input", (ev) => { if (ev.target.closest("[data-form=ticket]")) updateTicket(); });
  document.addEventListener("submit", (ev) => {
    const f = ev.target;
    ev.preventDefault();
    if (f.id === "search") {
      const q = f.q.value.trim();
      const lot = q.match(/^(?:lot\s*)?#(\d+)$/i) || q.match(/^lot\s*(\d+)$/i);
      if (lot) location.hash = `#/lot/${lot[1]}`;
      else if (E.isAddress(q)) location.hash = `#/miner/${E.getAddress(q)}`;
      else if (/^\d+$/.test(q)) location.hash = `#/epoch/${q}`;
      else toast("Enter an epoch number, an address or #lot", "err", 3000);
      return;
    }
    const name = f.dataset.form;
    if (forms[name]) runGuarded(f.querySelector("button:not([type=button])"), () => forms[name](f));
  });
  window.addEventListener("hashchange", () => { st.sendLot = null; render(); window.scrollTo(0, 0); });
  (async () => {
    try {
      st.cfg = await api("config");
      if (st.cfg.notice) { $(".strip").textContent = st.cfg.notice; $(".strip").hidden = false; }
    } catch (e) {
      view.innerHTML = `<div class="panel center"><h1>API unavailable</h1><p>${esc(e.message)}</p></div>`;
      return;
    }
    render();
    refreshChip();
    setInterval(tick, 1000);
    setInterval(() => { refreshChip(); const h = location.hash.replace(/^#\/?/, ""); if (h === "" || h.startsWith("miner/")) softRender(); }, 20000);
  })();
})();
