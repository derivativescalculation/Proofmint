"""ProofMint mining assistant.

Uses Claude (Anthropic API) when credentials are configured (ANTHROPIC_API_KEY or an `ant auth login`
profile); otherwise, or if a call fails, answers from a built-in rule-based troubleshooter. The assistant is
advisory only: it never signs anything and has no influence on proofs or rewards.

Anything that looks like a seed phrase or private key is caught before any model call and is never forwarded:
the question is answered with a fixed warning instead. Telemetry is scrubbed (credential-like keys are dropped
and secret-looking values are redacted) before it is used. This is a best-effort filter, so users are told
never to type secrets anywhere.
"""
from __future__ import annotations

import json
import os
import re

MODEL = "claude-opus-5-5"
MAX_TOKENS = 1500
SECRET_HINTS = re.compile(r"key|seed|mnemonic|private|secret|password|passphrase", re.I)
# 64 hex characters (a raw private key), with or without 0x, not part of a longer hex run.
HEX_KEY = re.compile(r"(?<![0-9a-fA-F])(?:0x)?[0-9a-fA-F]{64}(?![0-9a-fA-F])")
WORD = re.compile(r"[A-Za-z]+")
SECRET_WARNING = ("Never type a seed phrase or private key anywhere: not into the miner, this site or this assistant. "
                  "Nothing you typed was forwarded. If it was a real key or recovery phrase, treat that wallet as "
                  "compromised and move its funds to a new wallet now. (A transaction hash looks like a private key; "
                  "look transactions up on BscScan instead.)")
REDACTED = "[redacted]"


def _bip39_words() -> frozenset | None:
    try:
        import eth_account
        from pathlib import Path
        return frozenset((Path(eth_account.__file__).parent / "hdaccount" / "wordlist" / "english.txt").read_text().split())
    except Exception:
        return None


BIP39 = _bip39_words()


def _mnemonic_spans(text: str) -> list[tuple[int, int]]:
    """Character spans of 12 or more consecutive words that look like a recovery phrase: BIP-39 English words
    (or, without the word list, 12/15/18/21/24 short lowercase words)."""
    spans, run = [], []

    def flush():
        if BIP39 is not None and len(run) >= 12 or BIP39 is None and len(run) in (12, 15, 18, 21, 24):
            spans.append((run[0][0], run[-1][1]))
        run.clear()

    for m in WORD.finditer(text):
        w = m.group(0)
        ok = w.lower() in BIP39 if BIP39 is not None else (w.islower() and 3 <= len(w) <= 8)
        if ok:
            run.append((m.start(), m.end()))
        else:
            flush()
    flush()
    return spans

WIN = "ProofMint-Miner.exe"
SRC = "python -m proofminer"

FACTS = f"""ProofMint facts (authoritative; do not contradict):
- ProofMint is its own GPU proof-of-work protocol whose proofs are verified and settled on BNB Smart Chain.
  It is not BNB Chain consensus mining.
- Algorithm: Autolykos v2 (Ergo), unmodified. Memory table of N = 2^26 elements (2 GiB VRAM; GPUs with 4 GB+).
  The table is rebuilt each epoch.
- Epochs last 1 hour. Proofs for an epoch are accepted until 10 minutes after it ends (the grace window);
  rewards can be claimed after that.
- Reward per epoch is 500, 2,000 or 20,000 PROOF, set by the previous epoch's verified network hashrate
  (tiers at 4.5 GH/s and 45 GH/s). There is no halving. Total supply is capped at 21,000,000 PROOF.
  Each epoch's reward is split pro rata by verified work.
- A 2% mining fee is taken from every claim; miners receive 98% of their share.
- The miner chooses its difficulty once per epoch, before hashing; the difficulty is committed in the job header,
  so it cannot be changed afterwards. By default it aims for 2 proofs per epoch (--submissions-per-epoch).
  Expected reward per hash is the same for any difficulty; fewer, larger proofs cost less gas.
- Every proof is verified on-chain (~1.1M gas per submission).
- Two wallets:
  * The payout wallet receives the rewards. It must be a wallet the user controls and can sign with
    (not an exchange deposit address or a contract). Rewards sit in the lots contract until the payout wallet
    withdraws them or issues lots, and that needs a little BNB in the payout wallet.
  * The gas wallet is created locally by the miner, stays on that computer, and only pays gas for proofs and
    claims. The user funds it with a small amount of BNB.
- Rewards are claimed into mining lots: an entitlement that can be withdrawn as PROOF or issued as ERC-721
  lots of 10 PROOF each (redeemable once). Use the website's Portfolio page for Withdraw, Issue and Redeem,
  connected with the payout wallet. Never put the payout wallet's private key into the miner.
- Commands: on Windows, run `{WIN} <command>` (for example `{WIN} preflight`); from source, run
  `{SRC} <command>`. Useful commands: preflight, devices, selftest, bench, mine, claim.
- Miner backends: OpenCL (default) and CUDA (NVIDIA); measured on a GTX 1660 SUPER: 47.2 MH/s (OpenCL) and
  39.4 MH/s (CUDA). Only that card on Windows 11 has been tested.
- No profit is guaranteed. Network hashrate, PROOF price and gas costs change. Estimates exclude electricity
  and hardware."""


def _cmd(c: str) -> str:
    return f"`{WIN} {c}` (Windows) or `{SRC} {c}` (from source)"


PORTFOLIO = ("Use the Portfolio page: connect your payout wallet and use Withdraw, Issue or Redeem. "
             "Never put your payout wallet's private key into the miner.")

RULES = [
    # "-4" (OpenCL's CL_MEM_OBJECT_ALLOCATION_FAILURE) only as a standalone number: not in -40, -4.5, 2026-4 or v1-4x.
    (r"MEM_OBJECT_ALLOCATION|allocation fail|out of memory|OUT_OF_MEMORY|OpenBLAS|(?<![\w.-])-4(?![\w.])",
     f"The GPU table (2 GiB) could not be allocated. Run {_cmd('preflight')}: it reports free VRAM and Windows "
     "commit memory. Close memory-heavy applications (browsers, dev servers, games) or enlarge the page file, then "
     "retry. GPUs need at least 4 GB VRAM."),
    (r"InsufficientWork",
     "The chain rejected a proof as not meeting its difficulty. The miner re-checks every GPU result on the CPU "
     "before sending, so this usually means the job changed (new epoch) or the miner is out of date. Update the "
     "miner and make sure it points to the current ProofMining contract."),
    (r"DuplicateSolution",
     "That solution was already submitted for the same job. If you run several rigs for one payout address, each "
     "starts from a random nonce, so this is rare; it can also happen after re-sending a transaction."),
    (r"SubmissionWindowClosed|stale",
     "The proof arrived after the epoch's submission window (the 1-hour epoch plus 10 minutes of grace). Proofs "
     "are bound to their epoch; check your RPC latency and system clock. The miner skips proofs whose window is "
     "about to close."),
    (r"EpochNotOpen|NotStarted",
     "The epoch is not open yet. Mining starts at the contract's start time, and each epoch is opened by the "
     "first transaction after it begins; the miner opens it automatically."),
    (r"temperature|\bhot\b|thermal|\bfan\b|throttl",
     "Keep the GPU below ~80 C. The miner pauses at --max-temp (default 83 C). Improve airflow, lower the power "
     "limit with your vendor tool, or use --duty 0.8 to mine 80% of the time."),
    (r"\bcuda\b|nvrtc",
     "CUDA needs `cuda-python` and `nvidia-cuda-nvrtc-cu12` when running from source. On the measured GTX 1660 "
     "SUPER, OpenCL is faster (47.2 vs 39.4 MH/s), so OpenCL is the default; --backend auto falls back to OpenCL."),
    (r"slow|hashrate|MH/s|performance|optimi",
     f"Hashrate is mostly limited by memory performance. Close other GPU applications, keep the GPU cool, and "
     f"compare {_cmd('bench')} against the published benchmark for your card. Overclocking memory can help but is "
     "at your own risk; never raise power beyond your card's rated limits."),
    (r"\bgas\b|\bbnb\b|\bfee\b",
     "Each submission costs about 1.1M gas, paid by the miner's local gas wallet (fund it with a little BNB). "
     "The miner picks one difficulty per epoch so that it submits about 2 proofs per epoch "
     "(--submissions-per-epoch); fewer, larger proofs cost less gas for the same expected reward. A 2% mining "
     "fee is taken from claimed rewards. Withdrawing from the Portfolio page needs a little BNB in the payout wallet."),
    (r"\blots?\b|redeem|withdraw|portfolio|issue lots?",
     PORTFOLIO + " Lots are 10 PROOF each and can be redeemed once. The payout wallet must be one you can sign "
     "with (not an exchange address), and withdrawing needs a little BNB in it."),
    (r"exchange|payout (?:address|wallet)|deposit address",
     "The payout address must be a wallet you control and can sign with (for example a browser or mobile "
     "wallet), not an exchange deposit address or a contract: rewards wait in the lots contract until the payout "
     "wallet itself withdraws them, which needs a little BNB in that wallet. The miner only needs the address, "
     "never its private key."),
    (r"profit|earn|worth|price|estimat",
     "Use the estimator on the Mine page. It shows mined PROOF per day under the current network hashrate and "
     "the gas cost; it excludes electricity and hardware and is not a promise. No mining return is guaranteed."),
]


def contains_secret(text: str) -> bool:
    """True if `text` holds something shaped like a private key (64 hex) or a 12/24-word mnemonic."""
    if not text:
        return False
    return bool(HEX_KEY.search(text) or _mnemonic_spans(text))


def _scrub(s: str) -> str:
    s = HEX_KEY.sub(REDACTED, s)
    for a, b in reversed(_mnemonic_spans(s)):
        s = s[:a] + REDACTED + s[b:]
    return s


def sanitize(obj, depth: int = 0):
    """Drops credential-like keys and redacts secret-looking values before telemetry is used anywhere."""
    if depth > 8:
        return None
    if isinstance(obj, dict):
        return {str(k)[:100]: sanitize(v, depth + 1) for k, v in list(obj.items())[:200] if not SECRET_HINTS.search(str(k))}
    if isinstance(obj, list):
        return [sanitize(v, depth + 1) for v in obj[:200]]
    if isinstance(obj, str):
        return _scrub(obj[:2000])
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return _scrub(str(obj)[:2000])


def rule_answer(question: str, telemetry: dict) -> str:
    text = question + " " + json.dumps(telemetry)
    hits = [ans for pat, ans in RULES if re.search(pat, text, re.I)]
    try:
        hot = float(telemetry.get("temperature_c") or 0) >= 80
    except (TypeError, ValueError):
        hot = False
    if hot:
        hits.insert(0, RULES[5][1])
    if not hits:
        return (f"I could not match that to a known issue. Run {_cmd('selftest --vectors')} and {_cmd('preflight')}, "
                "then share the output (never share keys or seed phrases). Docs: README.md and docs/MINING.md.")
    return "\n\n".join(dict.fromkeys(hits))


def claude_answer(question: str, telemetry: dict, network: dict | None) -> str | None:
    """Returns Claude's answer, or None when Claude is unavailable, refuses or errors (caller falls back)."""
    try:
        import anthropic
    except ImportError:
        return None
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
            or os.environ.get("ANTHROPIC_PROFILE")):
        return None
    client = anthropic.Anthropic(timeout=30, max_retries=1)  # never hold a request thread for minutes
    context = json.dumps({"telemetry": telemetry, "network": network}, default=str)[:8000]
    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "low"},
            system=(
                "You are the ProofMint mining assistant. Help GPU miners configure the ProofMint miner, "
                "understand errors and mining statistics, and estimate costs. Be concise and practical. "
                "Never ask for or accept private keys or seed phrases; if a user offers one, tell them to stop "
                "and move funds to a new wallet. Never suggest putting the payout wallet's private key into the "
                "miner or any command line; withdrawing, issuing and redeeming lots is done on the website's "
                "Portfolio page with the payout wallet. Never promise profits. You have no ability to change "
                "proofs, rewards or transactions.\n\n" + FACTS
            ),
            messages=[{"role": "user", "content": f"Question: {question}\n\nMiner/network context (JSON): {context}"}],
        )
    except anthropic.RateLimitError:
        return None
    except anthropic.APIStatusError:
        return None
    except anthropic.APIConnectionError:
        return None
    except anthropic.APIError:  # anything else from the API: fall back to the built-in answers
        return None
    if response.stop_reason == "refusal":
        return None
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    return text or None


def answer(body: dict, api=None) -> dict:
    question = str(body.get("question", ""))[:4000]
    raw_telemetry = body.get("telemetry") or {}
    # Checked before anything else, and before any model call: a secret in the question is never forwarded
    # or echoed. Telemetry is scrubbed instead (it can legitimately hold 64-hex transaction hashes).
    if contains_secret(question):
        return {"source": "rules", "answer": SECRET_WARNING, "secretDetected": True}
    telemetry = sanitize(raw_telemetry if isinstance(raw_telemetry, dict) else {})
    network = None
    if api is not None:
        try:
            network = api.cached("network", 5, api.network)
        except Exception:
            network = None
    text = claude_answer(question, telemetry, network)
    if text:
        return {"source": "claude", "model": MODEL, "answer": text}
    return {"source": "rules", "answer": rule_answer(question, telemetry)}
