"""ProofMint mining assistant.

Uses Claude (Anthropic API) when credentials are configured (ANTHROPIC_API_KEY or an `ant auth login`
profile); otherwise, or if a call fails, answers from a built-in rule-based troubleshooter. The assistant is
advisory only: it never sees keys, never signs anything, and has no influence on proofs or rewards.
"""
from __future__ import annotations

import json
import os
import re

MODEL = "claude-opus-5-5"
SECRET_HINTS = re.compile(r"key|seed|mnemonic|private|secret|password", re.I)

FACTS = """ProofMint facts (authoritative; do not contradict):
- Algorithm: Autolykos v2 (Ergo), unmodified. Memory table of N = 2^26 elements (2 GiB VRAM; GPUs with 4 GB+).
  The table is rebuilt each epoch (~3.4 s on a GTX 1660 SUPER).
- Every proof is verified on-chain on BNB Smart Chain (~1.05-1.12M gas per submission).
- Emission is time-based: each epoch has a fixed reward split pro rata by verified work; a miner chooses its
  own per-proof difficulty (expected reward per hash is the same for any difficulty).
- Miner backends: OpenCL (default, any vendor; measured 47.2 MH/s on GTX 1660 SUPER) and CUDA (NVIDIA;
  measured 39.4 MH/s on the same card). Use --backend auto to try CUDA with OpenCL fallback.
- The miner needs only a beneficiary ADDRESS. A separate low-balance submitter key pays gas. Never share a
  seed phrase or the beneficiary wallet's private key with anyone or any software.
- Rewards are claimed after an epoch's window closes. With mining lots, claims credit an entitlement that
  can be issued as ERC-721 lots (fixed PROOF each, redeemable once) or withdrawn as PROOF directly.
- No profit is guaranteed. Network hashrate, PROOF price and gas costs change."""

RULES = [
    (r"-4|MEM_OBJECT_ALLOCATION|allocation fail|out of memory|OUT_OF_MEMORY|OpenBLAS",
     "The GPU table (2 GiB) could not be allocated. Run `python -m proofminer preflight`: it reports free VRAM "
     "and Windows commit memory. Close memory-heavy applications (browsers, dev servers, games) or enlarge the "
     "page file, then retry. GPUs need at least 4 GB VRAM."),
    (r"InsufficientWork",
     "The chain rejected a proof as not meeting its difficulty. The miner re-checks every GPU result on the CPU "
     "before sending, so this usually means the job changed (new epoch) or the header differs. Update the miner "
     "and make sure --contract points to the right ProofMining address."),
    (r"DuplicateSolution",
     "That nonce was already submitted for the same job. If you run several rigs for one beneficiary, each "
     "starts from a random nonce, so this is rare; it can also happen after re-sending a transaction."),
    (r"SubmissionWindowClosed|stale",
     "The proof arrived after the epoch's submission window (epoch end + grace). Proofs are bound to their "
     "epoch; check your RPC latency and system clock. The miner skips proofs whose window is about to close."),
    (r"EpochNotOpen|NotStarted",
     "The epoch is not open yet. Mining starts at the contract's start time, and each epoch is opened by the "
     "first transaction after it begins; the miner opens it automatically."),
    (r"temperature|hot|thermal|fan|throttl",
     "Keep the GPU below ~80 C. The miner pauses at --max-temp (default 83 C). Improve airflow, lower the power "
     "limit with your vendor tool, or use --duty 0.8 to mine 80% of the time."),
    (r"cuda|nvrtc",
     "CUDA needs `cuda-python` and `nvidia-cuda-nvrtc-cu12` installed. On the measured GTX 1660 SUPER, OpenCL "
     "is faster (47.2 vs 39.4 MH/s), so OpenCL is the default. --backend auto falls back to OpenCL."),
    (r"slow|hashrate|MH/s|performance|optimi",
     "Hashrate is mostly limited by memory performance. Close other GPU applications, keep the GPU cool, and "
     "compare `python -m proofminer bench` against the published benchmark for your card. Overclocking memory "
     "can help but is at your own risk; never raise power beyond your card's rated limits."),
    (r"gas|bnb|fee",
     "Each submission costs ~1.1M gas. The miner picks a difficulty so that it submits about 4 proofs per epoch "
     "(--submissions-per-epoch). Fewer, larger proofs cost less gas for the same expected reward."),
    (r"lot|redeem|withdraw",
     "After claiming, use `proofminer lots status` to see your entitlement, `lots issue` to mint lots, "
     "`lots redeem <id>` to turn a lot back into PROOF, or `lots withdraw` to take PROOF directly. These "
     "commands must be signed by the beneficiary's own wallet."),
    (r"profit|earn|worth|price",
     "Use the profitability estimator (/api/profitability) with your hashrate, power draw and electricity price. "
     "It is an estimate under current network conditions, not a promise; no mining return is guaranteed."),
]


def sanitize(obj):
    """Drops anything that looks like a credential before it is sent anywhere."""
    if isinstance(obj, dict):
        return {k: sanitize(v) for k, v in obj.items() if not SECRET_HINTS.search(str(k))}
    if isinstance(obj, list):
        return [sanitize(v) for v in obj[:200]]
    if isinstance(obj, str):
        return obj[:2000]
    return obj


def rule_answer(question: str, telemetry: dict) -> str:
    text = question + " " + json.dumps(telemetry)
    hits = [ans for pat, ans in RULES if re.search(pat, text, re.I)]
    if telemetry.get("temperature_c") and float(telemetry["temperature_c"]) >= 80:
        hits.insert(0, RULES[5][1])
    if not hits:
        return ("I could not match that to a known issue. Run `python -m proofminer selftest --vectors` and "
                "`python -m proofminer preflight`, then share the output. Docs: README.md and docs/STATUS.md.")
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
    client = anthropic.Anthropic()
    context = json.dumps({"telemetry": telemetry, "network": network}, default=str)[:8000]
    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "low"},
            system=(
                "You are the ProofMint mining assistant. Help GPU miners configure the ProofMint miner, "
                "understand errors and mining statistics, and estimate costs. Be concise and practical. "
                "Never ask for or accept private keys or seed phrases; if a user offers one, tell them to stop "
                "and move funds to a new wallet. Never promise profits. You have no ability to change proofs, "
                "rewards or transactions.\n\n" + FACTS
            ),
            messages=[{"role": "user", "content": f"Question: {question}\n\nMiner/network context (JSON): {context}"}],
        )
    except anthropic.RateLimitError:
        return None
    except anthropic.APIStatusError:
        return None
    except anthropic.APIConnectionError:
        return None
    if response.stop_reason == "refusal":
        return None
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    return text or None


def answer(body: dict, api=None) -> dict:
    question = str(body.get("question", ""))[:4000]
    telemetry = sanitize(body.get("telemetry") or {})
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
