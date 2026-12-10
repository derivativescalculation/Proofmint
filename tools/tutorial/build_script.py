"""Builds the walkthrough scene script from real captures.

    python tools/tutorial/build_script.py --shots DIR --log RUN.log --version 1.0.6 --out script.json
    (before launch, add --opens "13 Dec 2026, 02:39 UTC" to show the opening time on the end card)

DIR holds mine.png, dashboard.png and rects.json from capture.mjs (screenshots at 2x, CSS width 1440).
RUN.log is the packaged miner's own console output from a real run. Lines are selected from it, never written.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

W, BAR = 1700, 46          # browser window width and title bar height on the 1920x1080 stage
K = W / 1440               # stage pixels per CSS pixel of the captured page
WX, WY = 110, 90           # browser window position
TX, TY, TW, TH = 160, 110, 1600, 860   # terminal window
LINE, PAD = 19 * 1.62, 26  # terminal line height and padding


def page_point(rect: dict, fx: float = 0.5, fy: float = 0.5) -> tuple[float, float]:
    return WX + (rect["x"] + rect["w"] * fx) * K, WY + BAR + (rect["y"] + rect["h"] * fy) * K


def screen(world: tuple[float, float], cam: dict) -> tuple[float, float]:
    return 960 + (world[0] - cam["x"]) * cam["z"], 540 + (world[1] - cam["y"]) * cam["z"]


def ring_for(rect: dict, cam: dict, start: float, end: float, pad: float = 10) -> dict:
    x0, y0 = screen(page_point(rect, 0, 0), cam)
    x1, y1 = screen(page_point(rect, 1, 1), cam)
    return {"start": start, "end": end, "x": x0 - pad, "y": y0 - pad, "w": x1 - x0 + 2 * pad, "h": y1 - y0 + 2 * pad}


def pick_lines(log: str) -> list[dict]:
    """Real console lines, in order. Noise specific to the test machine (memory warnings caused by other
    programs on it) is left out; nothing is added or reworded."""
    keep, out = [], []
    skip = re.compile(r"PROBLEM|NOT ENOUGH MEMORY|skip-preflight|host RAM available|commit available|Warning|warn\(|^\s*$")
    for raw in log.splitlines():
        line = raw.rstrip()
        if skip.search(line):
            continue
        keep.append(line)
    want = [
        r"^ProofMint Miner", r"^Site:", r"rewards go", r"^Use a wallet you control", r"^Payout address \(", r"^Payout address\s*:",
        r"^Gas wallet\s*:", r"Send about", r"^\s+0x[0-9a-fA-F]{40}$", r"per proof", r"^Gas balance", r"N=67,108,864", r"engine:",
        r"table built", r"[1-9][0-9]*\.[0-9]+ MH/s total", r" accepted  epoch", r" accepted  epoch", r"epoch \d+ has started",
        r" accepted  epoch", r"^\S+\s+claimed\s+\d+ epoch",
    ]
    used = set()
    for pat in want:
        for i, line in enumerate(keep):
            if i not in used and re.search(pat, line, re.I):
                used.add(i)
                break
    for i in sorted(used):
        out.append(keep[i])
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", type=Path, required=True)
    ap.add_argument("--log", type=Path, required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--opens", default="")
    ap.add_argument("--site", default="proofmint.io")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    rects = json.loads((a.shots / "rects.json").read_text())
    mine, dash = rects["mine"], rects.get("dashboard")
    raw = a.log.read_bytes()
    try:
        log_text = raw.decode("utf-8")
    except UnicodeDecodeError:
        log_text = raw.decode("cp1252", errors="replace")  # a piped console log is in the Windows code page
    lines = pick_lines(log_text)
    # A piped log doesn't contain what the user typed (a console echoes it). Show the payout address the miner
    # confirmed a line later, at the two prompts, exactly as a console window would.
    payout = next((m.group(1) for l in lines if (m := re.match(r"^Payout address\s*:\s*(0x[0-9a-fA-F]{40})", l))), "")
    expanded = []
    for l in lines:
        if l.startswith("Payout address (") and payout:
            prompt, _, rest = l.partition("): ")
            again, _, saved = rest.partition(": ")
            expanded += [prompt + "): " + payout, again + ": " + payout, saved]
        else:
            expanded.append(l)
    # The miner prints "…" (as in its source); a log captured through a pipe in the Windows code page shows U+FFFD instead.
    lines = [l.replace("Trust Wallet�", "Trust Wallet…")[:150] for l in expanded]
    img = lambda name: (a.shots / name).resolve().as_uri()

    scenes, captions, rings, cursor = [], [], [], []
    t = 0.0
    # 1. title
    scenes.append({"id": "title", "kind": "title", "start": 0, "end": 4.6, "title": "Mine <em>PROOF</em>",
                   "sub": "Set up the ProofMint miner in a few minutes", "pills": ["Windows 10 / 11", f"v{a.version}", "BNB Smart Chain"]})
    # 2. Mine page: overview, zoom to the download button, click, then the checksum
    t = 4.0
    dl, sha, cmd = mine["download"], mine["sha"], mine["cmd"]
    over = {"x": 960, "y": WY + BAR + 380 * K, "z": 0.95}
    c_dl = {"x": page_point(dl)[0], "y": page_point(dl)[1] - 40, "z": 1.85}
    c_sha = {"x": page_point(sha)[0], "y": page_point(sha)[1] - 60, "z": 1.85}
    scenes.append({"id": "mine", "kind": "browser", "start": t, "end": t + 11.5, "url": f"{a.site}/#/mine", "image": img("mine.png"),
                   "win": {"x": WX, "y": WY, "w": W, "h": BAR + mine["page"]["h"] * K},
                   "camera": [{"t": 0, **over}, {"t": 1.4, **over}, {"t": 3.2, **c_dl}, {"t": 6.4, **c_dl}, {"t": 7.6, **c_sha}, {"t": 9.4, **c_sha}, {"t": 11.5, **over}]})
    btn = screen(page_point(dl), c_dl)
    cursor.append({"start": t + 3.4, "end": t + 6.6, "moveEnd": t + 4.6, "from": [btn[0] + 420, btn[1] + 260], "to": list(btn), "click": t + 4.9})
    rings.append(ring_for(sha, c_sha, t + 7.8, t + 9.6))
    captions += [{"start": t + 1.0, "end": t + 7.4, "n": "1", "title": "Download the miner", "text": "One click on the Mine page. The file comes from the GitHub release."},
                 {"start": t + 7.6, "end": t + 10.8, "n": "", "title": "Check the SHA-256", "text": "The release publishes it; the command line below checks it for you."}]
    # 3. command line
    t += 11.0
    ps = [
        {"at": 0.4, "text": 'PS C:\\Users\\you\\Downloads> $ProgressPreference = "SilentlyContinue"', "type": True, "cps": 60},
        {"at": 1.6, "text": "PS C:\\Users\\you\\Downloads> iwr https://github.com/derivativescalculation/Proofmint/releases/download/…/ProofMint-Miner.zip -OutFile ProofMint-Miner.zip", "type": True, "cps": 90},
        {"at": 3.6, "text": 'PS C:\\Users\\you\\Downloads> if ((Get-FileHash ProofMint-Miner.zip).Hash -ne "<published SHA-256>") { throw "checksum mismatch" }', "type": True, "cps": 90},
        {"at": 5.4, "text": "PS C:\\Users\\you\\Downloads> Expand-Archive ProofMint-Miner.zip -DestinationPath . -Force", "type": True, "cps": 80},
        {"at": 6.6, "text": "PS C:\\Users\\you\\Downloads> .\\ProofMint-Miner\\ProofMint-Miner.exe", "type": True, "cps": 60},
    ]
    scenes.append({"id": "ps", "kind": "terminal", "start": t, "end": t + 8.6, "title": "Windows PowerShell", "lines": ps,
                   "win": {"x": TX, "y": TY, "w": TW, "h": TH},
                   "camera": [{"t": 0, "x": 960, "y": 540, "z": 0.98}, {"t": 2.0, "x": 960, "y": 300, "z": 1.12}, {"t": 8.6, "x": 960, "y": 330, "z": 1.12}]})
    captions.append({"start": t + 0.8, "end": t + 8.0, "n": "", "title": "Or paste one command", "text": "Download, checksum, unzip and start. It's on the Mine page."})
    # 4. the miner's console: setup, gas wallet, mining, claims (real output, revealed over time)
    t += 8.0
    con, at = [], 0.6
    for line in lines:
        entry = {"at": at, "text": line}
        if (re.match(r"^Payout address \(", line) or line.startswith("Type the address again")) and payout:
            entry = {"at": at, "text": line, "type": True, "cps": 26}
            at += 1.9
        if " accepted  epoch" in line:
            entry["cls"] = "ok"
            at += 1.6
        elif re.search(r"claimed\s+\d+ epoch", line):
            entry["cls"] = "ok"
            at += 1.2
        elif "MH/s total" in line or "table built" in line:
            at += 1.0
        else:
            at += 0.55
        con.append(entry)
    dur = at + 4.0
    y_of = lambda i: TY + BAR + PAD + LINE * (i + 0.5)
    find = lambda pat: next((i for i, l in enumerate(con) if re.search(pat, l["text"])), None)
    i_pay, i_gas, i_acc, i_clm = find(r"^Payout address \("), find(r"Send about"), find(r"accepted  epoch"), find(r"claimed\s+\d+ epoch")
    cam = [{"t": 0, "x": 960, "y": 540, "z": 0.98}]
    if i_pay is not None:
        cam += [{"t": con[i_pay]["at"] - 0.6, "x": 790, "y": y_of(i_pay), "z": 1.55}, {"t": con[i_pay]["at"] + 2.6, "x": 790, "y": y_of(i_pay), "z": 1.55}]
    if i_gas is not None:
        cam += [{"t": con[i_gas]["at"] + 0.2, "x": 790, "y": y_of(i_gas + 1), "z": 1.6}, {"t": con[i_gas]["at"] + 3.6, "x": 790, "y": y_of(i_gas + 1), "z": 1.6}]
    if i_acc is not None:
        cam += [{"t": con[i_acc]["at"] - 0.8, "x": 960, "y": 540, "z": 1.0}, {"t": con[i_acc]["at"] + 0.4, "x": 800, "y": y_of(i_acc), "z": 1.45},
                {"t": con[i_acc]["at"] + 3.0, "x": 800, "y": y_of(i_acc + 1), "z": 1.45}]
    if i_clm is not None:
        cam += [{"t": con[i_clm]["at"] + 0.2, "x": 800, "y": y_of(i_clm), "z": 1.5}, {"t": con[i_clm]["at"] + 3.2, "x": 800, "y": y_of(i_clm), "z": 1.5}]
    cam.append({"t": dur, "x": 960, "y": 540, "z": 1.0})
    cam.sort(key=lambda k: k["t"])
    scenes.append({"id": "miner", "kind": "terminal", "start": t, "end": t + dur, "title": "ProofMint-Miner.exe", "lines": con,
                   "win": {"x": TX, "y": TY, "w": TW, "h": TH}, "camera": cam})
    if i_pay is not None:
        captions.append({"start": t + con[i_pay]["at"] - 0.8, "end": t + con[i_pay]["at"] + 3.2, "n": "2", "title": "Paste your payout address",
                         "text": "A wallet you control (MetaMask, Trust…). Never an exchange deposit address."})
    if i_gas is not None:
        captions.append({"start": t + con[i_gas]["at"], "end": t + con[i_gas]["at"] + 4.2, "n": "3", "title": "Send ~0.005 BNB to the gas wallet",
                         "text": "Created on your PC. It only pays network fees, about 90 proofs' worth."})
    if i_acc is not None:
        captions.append({"start": t + con[i_acc]["at"] - 0.6, "end": t + con[i_acc]["at"] + 3.6, "n": "", "title": "Mining starts by itself",
                         "text": "Every proof is verified by the contract on BNB Smart Chain."})
    if i_clm is not None:
        captions.append({"start": t + con[i_clm]["at"], "end": t + con[i_clm]["at"] + 3.6, "n": "", "title": "Rewards are claimed automatically",
                         "text": "Withdraw them as PROOF, or as mining lots, on the Portfolio page."})
    t += dur - 0.4
    # 5. dashboard
    if dash:
        cards, status, act = dash["cards"], dash["status"], dash["activity"]
        over_d = {"x": 960, "y": WY + BAR + 420 * K, "z": 0.95}
        c_cards = {"x": page_point(cards)[0], "y": page_point(cards)[1] + 30, "z": 1.35}
        c_act = {"x": page_point(act)[0], "y": page_point(act)[1], "z": 1.35}
        scenes.append({"id": "dash", "kind": "browser", "start": t, "end": t + 10.5, "url": f"{a.site}/#/miner/0x…", "image": img("dashboard.png"),
                       "win": {"x": WX, "y": WY, "w": W, "h": BAR + dash["page"]["h"] * K},
                       "camera": [{"t": 0, **over_d}, {"t": 1.2, **over_d}, {"t": 3.0, **c_cards}, {"t": 5.6, **c_cards}, {"t": 7.4, **c_act}, {"t": 10.5, **c_act}]})
        captions.append({"start": t + 0.8, "end": t + 9.8, "n": "", "title": "Track your miner on the site",
                         "text": "Hashrate, proofs, rigs online, earnings and payouts, from verified on-chain data."})
        t += 10.0
    # 6. end card
    scenes.append({"id": "end", "kind": "end", "start": t, "end": t + 6.5, "title": "Start mining", "url": f"{a.site}/#/mine",
                   "sub": f"Mining opens {a.opens}" if a.opens else "Mining is open on BNB Smart Chain",
                   "small": f"Footage: ProofMint Miner {a.version} running on a local fork of BNB Smart Chain (test BNB, no real funds)."})
    script = {"duration": round(t + 6.5, 2), "scenes": scenes, "captions": captions, "rings": rings, "cursor": cursor}
    a.out.write_text(json.dumps(script, indent=1))
    print(f"{a.out}: {script['duration']} s, {len(con)} console lines")


if __name__ == "__main__":
    main()
