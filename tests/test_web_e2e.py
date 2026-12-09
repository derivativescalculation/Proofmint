"""Browser end-to-end test of the web app: headless Chrome drives the real UI against a local chain with the
full system deployed, through an injected EIP-1193 wallet that forwards to anvil (dev accounts are unlocked
there, so no key is involved). Every action is checked against chain state afterwards.

Skipped unless anvil, a Chrome/Chromium binary (or $CHROME) and the `websockets` package are available."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from eth_account import Account
from web3 import Web3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))

websockets = pytest.importorskip("websockets")
import deploy_system  # noqa: E402
from indexer.api import Api, make_handler  # noqa: E402
from indexer.assistant import answer  # noqa: E402
from indexer.indexer import Indexer  # noqa: E402
from test_indexer_api import ALICE, BOB, DEPLOYER, _port, _send  # noqa: E402

CHROME_PATHS = [os.environ.get("CHROME", ""), r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]


def _chrome():
    for p in CHROME_PATHS:
        if p and Path(p).exists():
            return p
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        if shutil.which(name):
            return shutil.which(name)
    return None


WALLET = """
window.ethereum = { on() {}, removeListener() {},
  async request({ method, params }) {
    if (method === 'eth_requestAccounts' || method === 'eth_accounts') return ['%s'];
    if (method.startsWith('wallet_')) return null;
    const r = await fetch('%s', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ jsonrpc: '2.0', id: 1, method, params: params || [] }) });
    const j = await r.json();
    if (j.error) throw Object.assign(new Error(j.error.message), { code: j.error.code, data: j.error.data });
    return j.result;
  } };
"""


@pytest.fixture(scope="module")
def chain():
    chrome = _chrome()
    if not shutil.which("anvil") or not chrome:
        pytest.skip("anvil and Chrome/Chromium required")
    port = _port()
    anvil = subprocess.Popen(["anvil", "--port", str(port), "--silent"])
    rpc = f"http://127.0.0.1:{port}"
    w3 = Web3(Web3.HTTPProvider(rpc))
    for _ in range(100):
        if w3.is_connected():
            break
        time.sleep(0.1)
    dep, alice, bob = Account.from_key(DEPLOYER), Account.from_key(ALICE), Account.from_key(BOB)
    sysrec = deploy_system.deploy_system(w3, dep, "ci-lots", dep.address)
    sysrec["marketOpensAt"] = 0  # the launch opens trading a week after mining starts; here, right away
    abi = lambda n: json.loads((ROOT / f"miner/proofminer/abi/{n}.json").read_text())
    c = {k: w3.eth.contract(sysrec[k], abi=abi(k)) for k in ("ProofMining", "MiningLots", "ProofToken", "ProofMarket", "LotMarket")}
    usdt = w3.eth.contract(sysrec["quotes"]["USDT"], abi=deploy_system.artifact("MockERC20")["abi"])
    m, lots, tok, market, lotm = (c[k] for k in ("ProofMining", "MiningLots", "ProofToken", "ProofMarket", "LotMarket"))
    _send(w3, dep, m.functions.openEpoch())
    n = 0
    for who, k in ((alice, 3), (bob, 1)):
        for _ in range(k):
            n += 1
            _send(w3, dep, m.functions.submit(0, who.address, 0, n, 1))
    w3.provider.make_request("evm_increaseTime", [90])
    w3.provider.make_request("evm_mine", [])
    _send(w3, dep, m.functions.claim(0, alice.address))  # bob claims through the UI
    _send(w3, alice, lots.functions.issueLots(10))
    _send(w3, alice, lots.functions.withdraw(5 * 10**18, alice.address))
    _send(w3, alice, tok.functions.approve(market.address, 2**256 - 1))
    _send(w3, alice, market.functions.placeSell(usdt.address, 3 * 10**18, 2 * 10**18, 0))  # order 1
    _send(w3, dep, usdt.functions.mint(bob.address, 1000 * 10**18))
    _send(w3, bob, usdt.functions.approve(market.address, 2**256 - 1))
    _send(w3, bob, market.functions.placeBuy(usdt.address, 2 * 10**18, 3 * 10**18, 0))  # order 2
    _send(w3, alice, lots.functions.setApprovalForAll(lotm.address, True))
    _send(w3, alice, lotm.functions.list(2, usdt.address, 5 * 10**18, 0))
    _send(w3, bob, usdt.functions.approve(lotm.address, 2**256 - 1))
    _send(w3, bob, lotm.functions.placeBid(usdt.address, 4 * 10**18, 2, 0))  # bid 1
    _send(w3, alice, lots.functions.setApprovalForAll(lotm.address, False))  # the UI must request approvals itself
    w3.provider.make_request("anvil_mine", [80])

    tmp = Path(tempfile.mkdtemp())
    db = str(tmp / "index.db")
    idx = Indexer(rpc, sysrec, db, [], step=500, confirmations=0)
    while idx.sync_once():
        pass
    threading.Thread(target=idx.run, args=(0.5,), daemon=True).start()
    http = _port()
    srv = ThreadingHTTPServer(("127.0.0.1", http), make_handler(Api(rpc, sysrec, db), answer))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield {"w3": w3, "rpc": rpc, "app": f"http://127.0.0.1:{http}", "chrome": chrome, "tmp": tmp, "alice": alice.address, "bob": bob.address,
           "m": m, "lots": lots, "tok": tok, "market": market, "lotm": lotm, "lot_size": lots.functions.lotSize().call()}
    srv.shutdown()
    anvil.terminate()
    shutil.rmtree(tmp, ignore_errors=True)  # browser profile and index (can be hundreds of MB per run)


class Browser:
    def __init__(self, ws, chain):
        self.ws, self.c, self.n, self.script = ws, chain, 0, None

    async def call(self, method, **params):
        self.n += 1
        my = self.n
        await self.ws.send(json.dumps({"id": my, "method": method, "params": params}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") == my:
                return msg.get("result", msg)

    async def js(self, expr):
        r = await self.call("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        return r.get("result", {}).get("value")

    async def wait(self, expr, timeout=20):
        for _ in range(int(timeout * 10)):
            v = await self.js(expr)
            if v:
                return v
            await asyncio.sleep(0.1)
        page = await self.js("location.hash + ' | ' + document.querySelector('main').innerText.slice(0, 3000) + ' | toast: ' + document.querySelector('#toast').innerText")
        raise AssertionError(f"timed out waiting for: {expr} -- page: {page}")

    async def as_account(self, addr):
        if self.script:
            await self.call("Page.removeScriptToEvaluateOnNewDocument", identifier=self.script)
        self.script = (await self.call("Page.addScriptToEvaluateOnNewDocument", source=WALLET % (addr, self.c["rpc"])))["identifier"]

    async def connect_wallet(self, short_addr):
        """Connects through the site's wallet modal (the injected test wallet appears under "On this device")."""
        await self.wait("!!document.querySelector('#wallet-root .wm-trigger:not([aria-hidden])')")
        if short_addr.lower() in ((await self.js("(document.querySelector('.wm-connected') || {}).innerText || ''")) or "").lower():
            return
        await self.js("document.querySelector('#wallet-root .wm-trigger').click()")
        await self.wait("!!document.querySelector('.wm-section .wm-row')")
        await self.js("document.querySelector('.wm-section .wm-row').click()")
        await self.wait(f"(t => t.toLowerCase().includes({json.dumps(short_addr.lower())}))((document.querySelector('.wm-connected') || {{}}).innerText || '')", timeout=30)

    async def goto(self, route):
        await self.call("Page.navigate", url=f"{self.c['app']}/?t={time.time()}#/{route}")
        await self.wait("!!document.querySelector('main') && !document.querySelector('main .skeleton')")

    async def act(self, selector, fill=None):
        """Optionally fills inputs, clicks `selector`, and waits for the final toast of the action."""
        for attempt in range(4):  # an item indexed a moment ago may need a reload to appear
            try:
                await self.wait(f"!!document.querySelector({json.dumps(selector)})", timeout=6)
                break
            except AssertionError:
                if attempt == 3:
                    raise
                await self.goto((await self.js("location.hash")).lstrip("#/"))
        if fill:
            await self.js(fill)
        await self.js("document.querySelector('#toast').hidden = true; document.querySelector('#toast').innerText = ''")
        await self.js(f"document.querySelector({json.dumps(selector)}).click()")
        t = await self.wait("(t => !document.querySelector('#toast').hidden && (/failed/.test(t) || (/confirmed/.test(t) && !/^Approve/.test(t))) && t)"
                            "(document.querySelector('#toast').innerText)", timeout=60)
        self.c["w3"].provider.make_request("anvil_mine", [70])  # past anvil's "finalized" lag so the indexer sees it
        await asyncio.sleep(3)  # indexer poll + API cache
        return t


def run_browser(chain, scenario):
    port = _port()
    proc = subprocess.Popen([chain["chrome"], "--headless=new", "--disable-gpu", f"--remote-debugging-port={port}",
                             f"--user-data-dir={chain['tmp'] / 'chrome'}", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        tabs = None
        for _ in range(100):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
                break
            except OSError:
                time.sleep(0.2)
        assert tabs, "Chrome did not start"
        url = [t for t in tabs if t["type"] == "page"][0]["webSocketDebuggerUrl"]

        async def main():
            async with websockets.connect(url, max_size=80_000_000) as ws:
                b = Browser(ws, chain)
                await b.call("Page.enable")
                await b.call("Runtime.enable")
                await scenario(b)

        asyncio.run(main())
    finally:
        proc.terminate()


def test_web_app_end_to_end(chain):
    c = chain
    lots, tok, market, lotm, m = c["lots"].functions, c["tok"].functions, c["market"].functions, c["lotm"].functions, c["m"].functions
    LOT, BOBA, ALI = c["lot_size"], c["bob"], c["alice"]
    owned = lambda a: json.load(urllib.request.urlopen(f"{c['app']}/api/lots?owner={a}"))["lots"]

    async def scenario(b: Browser):
        # every page renders without error and without horizontal overflow, desktop and phone
        await b.as_account(BOBA)
        for w, h, mobile in ((1366, 900, False), (375, 812, True)):
            await b.call("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=mobile)
            for r in ("", "explorer", "explorer/proofs", "explorer/miners", "epoch/0", f"miner/{ALI}", "lot/1", "trade", "trade/lots", "portfolio", "mine"):
                await b.goto(r)
                await asyncio.sleep(0.3)
                v = await b.js("({w: innerWidth, sw: document.documentElement.scrollWidth, t: document.querySelector('main').innerText})")
                assert v["sw"] <= v["w"], f"/{r} overflows at {w}px"
                assert "Unavailable" not in v["t"] and "Not found" not in v["t"], f"/{r}: {v['t'][:200]}"
        await b.call("Emulation.clearDeviceMetricsOverride")
        await b.goto("mine")
        page = await b.js("({dl: [...document.querySelectorAll('main a')].find(a => a.innerText.startsWith('Download'))?.href, faq: document.querySelectorAll('.faq details').length})")
        assert page["dl"].startswith("https://github.com/derivativescalculation/Proofmint/releases/download/") and page["dl"].endswith(".zip"), page
        assert page["faq"] == 9, page
        # miner dashboard: stat strip, chart, rigs and every tab
        await b.goto(f"miner/{ALI}")
        await asyncio.sleep(0.3)
        dash = await b.js("({rigs: document.querySelectorAll('main tbody tr').length, line: !!document.querySelector('.mchart path.line'), k: [...document.querySelectorAll('.mcard .k')].map(e => e.innerText)})")
        assert dash["rigs"] >= 1 and dash["line"] and dash["k"][0].lower() == "unclaimed", dash
        if os.environ.get("PROOFMINT_SHOTS"):  # optional screenshots for design review
            for w, h, mobile, name in ((1366, 900, False, "desktop"), (390, 844, True, "phone")):
                await b.call("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=mobile)
                await b.goto(f"miner/{ALI}")
                await asyncio.sleep(0.5)
                shot = await b.call("Page.captureScreenshot", format="png", captureBeyondViewport=True)
                Path(os.environ["PROOFMINT_SHOTS"].replace(".png", f"-{name}.png")).write_bytes(base64.b64decode(shot["data"]))
            await b.call("Emulation.clearDeviceMetricsOverride")
        for t in ("proofs", "payouts", "lots"):
            await b.goto(f"miner/{ALI}/{t}")
            await asyncio.sleep(0.3)
            txt = await b.js("document.querySelector('main').innerText")
            assert "Unavailable" not in txt and "Not found" not in txt, (t, txt[:200])
        await b.goto("trade")
        assert await b.js("document.querySelector('#ticket-go').innerText") == "Connect wallet"

        # bob: silent reconnect, claim, issue, withdraw, redeem, send
        await b.goto("portfolio")
        await b.connect_wallet(BOBA[:4] + "…" + BOBA[-4:])
        assert "0x90…b906" in (await b.js("document.querySelector('.wm-connected').innerText")).lower()
        t = await b.act("[data-act=claim]")
        assert "confirmed" in t and m.claimed(0, BOBA).call(), t
        # gas wallets: listed with their BNB, and Refill sends BNB from the connected wallet
        await b.goto("portfolio")
        rig = json.load(urllib.request.urlopen(f"{c['app']}/api/miners/{BOBA}"))["stats"]["rigs"][0]["address"]
        text = await b.js("document.querySelector('main').innerText")
        assert "Gas wallets" in text and "BNB" in text, text[:400]
        before = c["w3"].eth.get_balance(rig)
        t = await b.act("[data-form=refill] button", "document.querySelector('[data-form=refill] [name=amount]').value = '0.001'")
        assert "confirmed" in t and c["w3"].eth.get_balance(rig) - before == 10**15, t
        # track a gas wallet by hand (e.g. an older miner): it shows with its full address and balance, then can be removed
        extra = "0x000000000000000000000000000000000000bEEF"
        await b.goto("portfolio")
        await b.js(f"document.querySelector('[data-form=gasAdd] [name=addr]').value = '{extra}'; document.querySelector('[data-form=gasAdd] button').click()")
        await b.wait(f"document.querySelector('main').innerText.includes('{extra}')", timeout=15)
        removable = await b.js("[...document.querySelectorAll('[data-act=gasRemove]')].map(e => e.dataset.to)")
        assert extra in removable, removable  # tracked, with a remove button
        assert "needs bnb" in (await b.js("document.querySelector('main').innerText")).lower()  # 0 BNB: flagged so it gets refilled
        await b.js("document.querySelector('[data-act=gasRemove]').click()")
        await b.wait(f"!document.querySelector('main').innerText.includes('{extra}')", timeout=15)
        await b.goto("portfolio")
        prog = lots.progress(BOBA).call()
        t = await b.act("[data-form=issue] button", "document.querySelector('[data-form=issue] [name=n]').value = '3'")
        assert "confirmed" in t and lots.balanceOf(BOBA).call() == 3 and lots.progress(BOBA).call() == prog - 3 * LOT, t
        await b.goto("portfolio")
        bal = tok.balanceOf(BOBA).call()
        t = await b.act("[data-form=withdraw] button:not([type=button])", "document.querySelector('[data-form=withdraw] [name=amount]').value = '1.25'")
        assert "confirmed" in t and tok.balanceOf(BOBA).call() == bal + 125 * 10**16, t
        mine = owned(BOBA)
        assert len(mine) == 3
        await b.goto("portfolio")
        bal = tok.balanceOf(BOBA).call()
        t = await b.act(f"[data-act=redeem][data-id='{mine[0]}']")
        assert "confirmed" in t and lots.isRedeemed(mine[0]).call() and tok.balanceOf(BOBA).call() == bal + LOT, t
        await b.goto("portfolio")
        await b.js(f"document.querySelector(\"[data-act=sendOpen][data-id='{mine[1]}']\").click()")
        t = await b.act(f"[data-form=send][data-id='{mine[1]}'] button:not([type=button])",
                        f"document.querySelector(\"[data-form=send][data-id='{mine[1]}'] [name=to]\").value = '{ALI}'")
        assert "confirmed" in t and lots.ownerOf(mine[1]).call() == ALI, t

        # Trade page. The order button always says what happens next or what is missing.
        TICKET = "document.querySelector('[data-form=ticket]')"
        poke = f"{TICKET}.dispatchEvent(new Event('input', {{bubbles: true}}))"
        go_text = "document.querySelector('#ticket-go').innerText"

        async def ticket(side=None, mode=None, **fields):
            """Selects side/mode, fills the ticket and returns the order button's label once it settles."""
            for k, v in (("mode", mode), ("side", side)):
                if v:
                    await b.js(f"document.querySelector('.ticket [data-ticket={k}][data-v={v}]').click()")
                    await b.wait(f"document.querySelector('.ticket [data-ticket={k}][data-v={v}]').classList.contains('on')")
            fill = "; ".join(f"f['{k}'].value = '{v}'" for k, v in fields.items())
            await b.js(f"(f => {{ {fill}; }})({TICKET}); {poke}")
            await asyncio.sleep(0.4)
            return await b.js(go_text)

        # bob: instant buy routed to alice's ask, buy a listed lot, a limit sell with expiry, cancel it
        await b.goto("trade")
        bar = await b.js("document.querySelector('.mkt-bar').innerText")
        assert "BUY NOW FROM" in bar.upper() and "SELL NOW AT" in bar.upper(), bar
        label = await ticket(side="buy", mode="market", amount="0.5")
        assert label == "Buy 0.5 PROOF", label
        summary = await b.js("document.querySelector('#ticket-sum').innerText")
        assert "You pay about" in summary and "Average price" in summary and "Fee" in summary, summary
        bal = tok.balanceOf(BOBA).call()
        t = await b.act("#ticket-go")
        assert "confirmed" in t and tok.balanceOf(BOBA).call() == bal + 5 * 10**17, t
        await b.goto("trade")
        bar = await b.js("document.querySelector('.mkt-bar').innerText")
        assert "3" in bar.split("\n")[bar.upper().split("\n").index("LAST PRICE") + 1], bar  # last trade at 3 USDT
        assert "2" in await b.js("document.querySelector('.ticket').innerText")  # balance line shows bob's holdings
        await b.goto("trade/lots")
        intro = await b.js("document.querySelector('.lot-intro').innerText")
        assert "What is a mining lot?" in intro and "PER PROOF" in intro.upper(), intro
        t = await b.act("[data-act=buyListing][data-id='2']")
        assert "confirmed" in t and lots.ownerOf(2).call() == BOBA, t
        await b.goto("trade")
        nxt = market.nextOrderId().call()
        label = await ticket(side="sell", mode="limit", price="4.5", amount="0.25", hours="24")
        assert label == "Place sell order", label
        assert "You lock now" in await b.js("document.querySelector('#ticket-sum').innerText")
        t = await b.act("#ticket-go")
        o = market.getOrder(nxt).call()
        assert "confirmed" in t and o[0] == BOBA and o[1] == 0 and o[3] == 45 * 10**17 and o[4] == 25 * 10**16 and o[7] > 0, (t, o)
        await b.goto("trade")
        assert "0%" in await b.js("[...document.querySelectorAll('.panel')].find(p => p.innerText.includes('Your open orders')).innerText")
        t = await b.act(f"[data-act=cancelOrder][data-id='{nxt}']")
        assert "confirmed" in t and not market.isActive(nxt).call(), t

        # alice: guarded states, instant sell into bob's buy order, sell lots to the best bid, list + cancel, bid
        await b.as_account(ALI)
        await b.goto("trade")
        await b.connect_wallet(ALI[:4] + "…" + ALI[-4:])
        await b.goto("trade")
        label = await ticket(side="buy", mode="market", amount="1")
        assert label == "No PROOF for sale yet" and await b.js("document.querySelector('#ticket-go').disabled"), label  # only her own ask is left
        label = await ticket(side="buy", mode="limit", price="2", amount="10")
        assert label == "Not enough USDT" and await b.js("document.querySelector('#ticket-go').disabled"), label  # 20 USDT needed, she has 1.5
        await b.goto("trade")
        label = await ticket(side="sell", mode="market", amount="1")
        assert label == "Sell 1 PROOF", label
        assert "You get about" in await b.js("document.querySelector('#ticket-sum').innerText")
        t = await b.act("#ticket-go")
        assert "confirmed" in t and market.getOrder(2).call()[4] == 2 * 10**18, t
        a_lots = owned(ALI)
        await b.goto("trade/lots")
        yours = await b.js("[...document.querySelectorAll('.panel')].find(p => p.innerText.includes('Your lots')).innerText")
        assert "Sell now" in yours and "List for sale" in yours, yours
        t = await b.act("[data-act=sellToBid][data-id='1']", "document.querySelector('[data-n=\"1\"]').value = '2'")
        assert "confirmed" in t and all(lots.ownerOf(i).call() == BOBA for i in a_lots[:2]), t
        lid = owned(ALI)[0]
        await b.goto("trade/lots")
        t = await b.act("[data-form=list] button:not([type=button])",
                        f"(f => {{ f.id.value = '{lid}'; f.price.value = '7'; }})(document.querySelector('[data-form=list]'))")
        assert "confirmed" in t and lotm.listings(lid).call()[0] == ALI, t
        await b.goto("trade/lots")
        t = await b.act(f"[data-act=cancelListing][data-id='{lid}']")
        assert "confirmed" in t and lots.ownerOf(lid).call() == ALI, t
        await b.goto("trade/lots")
        nb = lotm.nextBidId().call()
        t = await b.act("[data-form=bid] button.block", "(f => { f.price.value = '3'; f.qty.value = '1'; })(document.querySelector('[data-form=bid]'))")
        assert "confirmed" in t and lotm.bids(nb).call()[0] == ALI, t

        # a failing transaction surfaces a readable error instead of hanging
        await b.goto("portfolio")
        t = await b.act("[data-form=withdraw] button:not([type=button])", "document.querySelector('[data-form=withdraw] [name=amount]').value = '999999'")
        assert "failed" in t, t

        # estimator and assistant panels
        await b.goto("mine")
        await b.wait("!!document.querySelector('.wm-connected')")  # wallet settled: no re-render mid-form
        await asyncio.sleep(0.5)
        await b.js("document.querySelector('[data-form=profit] button').click()")
        est = await b.wait("document.querySelector('#profit').innerText")
        assert "You'd mine" in est and "Gas per" in est and "price to see profit" in est and "power" not in est.lower(), est
        await b.wait("!document.querySelector('[data-form=profit] button').disabled")
        await b.js("document.querySelector('[data-form=profit] [name=proof_usd]').value = '0.01'")
        await b.js("document.querySelector('[data-form=profit] button').click()")
        assert "Profit / day" in await b.wait("(t => t.includes('Profit / day') && t)(document.querySelector('#profit').innerText)")
        await b.js("document.querySelector('[data-form=assist] [name=question]').value = 'my miner says MEM_OBJECT_ALLOCATION_FAILURE'")
        await b.js("document.querySelector('[data-form=assist] button').click()")
        assert "preflight" in await b.wait("(t => t.includes('preflight') && t)(document.querySelector('#assist').innerText)")

    run_browser(c, scenario)
