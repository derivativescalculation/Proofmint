"""Single-process host for a container platform (Railway): the indexer in a background thread plus the
public API and web app, configured entirely from environment variables.

    PROOFMINT_RPC          JSON-RPC endpoint for reads (required)
    PROOFMINT_LOGS_RPC     comma-separated eth_getLogs endpoints (optional; public BSC seeds don't serve logs)
    PROOFMINT_SYSTEM_JSON  deployment record as inline JSON, or
    PROOFMINT_SYSTEM_FILE  path to it inside the image (e.g. deployments/56-system.json)
    PROOFMINT_DB           SQLite path; put it on a volume (default /data/proofmint-index.db)
    PROOFMINT_CONFIRMATIONS, PROOFMINT_STEP, PROOFMINT_INTERVAL   indexer tuning
    PROOFMINT_WATCHDOG_STALE_SECONDS   exit if the index stops advancing while the chain moves (default 600)
    PORT                   HTTP port (set by the platform; default 8080)
    ANTHROPIC_API_KEY      optional; enables the AI mining assistant (built-in rules otherwise)

No private key is needed or read: the service only reads the chain.

A watchdog exits the process (status 1) when the indexer thread dies, or when the indexed block has not
advanced for PROOFMINT_WATCHDOG_STALE_SECONDS while the chain head kept moving, so the platform restarts it.
It does not exit while the RPC is unreachable (a restart would not help; the indexer backs off and resumes).
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from indexer.api import Api, make_handler  # noqa: E402
from indexer.assistant import answer  # noqa: E402
from indexer.indexer import Indexer  # noqa: E402


def env(name: str, default: str | None = None) -> str:
    v = os.environ.get(name, default)
    if v is None or v == "":
        sys.exit(f"missing required environment variable {name}")
    return v


def load_system() -> dict:
    if os.environ.get("PROOFMINT_SYSTEM_JSON"):
        return json.loads(os.environ["PROOFMINT_SYSTEM_JSON"])
    path = Path(env("PROOFMINT_SYSTEM_FILE"))
    return json.loads((path if path.is_absolute() else ROOT / path).read_text())


def _die(reason: str) -> None:
    print(time.strftime("%H:%M:%S"), f"watchdog: {reason}; exiting so the platform restarts the service", flush=True)
    os._exit(1)


def watchdog(idx, thread: threading.Thread, chain_head, stale_after: float = 600, period: float = 30,
             exit_fn=_die, clock=time.monotonic, sleep=time.sleep, stop: threading.Event | None = None) -> None:
    """Calls `exit_fn(reason)` (a process restart) only when restarting can help: the indexer `thread` died, or
    its loop stopped turning (`idx.heartbeat` older than `stale_after`). An index that stops advancing while the
    loop keeps running means an upstream RPC problem (logs endpoint down or lagging, rate limits); a restart
    cannot fix that, so it is reported (log line, /api/health `stale`) and the site keeps serving."""
    seen, since, head_then, warned = idx.indexed_to, clock(), None, False
    while not (stop and stop.is_set()):
        sleep(period)
        if not thread.is_alive():
            return exit_fn("indexer thread is not running")
        beat = getattr(idx, "heartbeat", None)
        if beat is not None and clock() - beat >= stale_after:
            return exit_fn(f"indexer loop has not run for {int(clock() - beat)} s")
        now, cur = clock(), idx.indexed_to
        if cur != seen:
            seen, since, head_then, warned = cur, now, None, False
            continue
        try:
            head = chain_head()
        except Exception:
            continue
        if head_then is None:
            head_then = head
            continue
        if now - since >= stale_after and head > head_then and head > cur and not warned:
            warned = True
            print(time.strftime("%H:%M:%S"), f"watchdog: indexed block {cur} unchanged for {int(now - since)} s while the chain "
                  f"moved {head_then} -> {head}; indexer loop alive, last error {getattr(idx, 'last_error', None)}", flush=True)


def main() -> None:
    rpc = env("PROOFMINT_RPC")
    system = load_system()
    db = env("PROOFMINT_DB", "/data/proofmint-index.db")
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    logs_rpc = [u for u in os.environ.get("PROOFMINT_LOGS_RPC", "").split(",") if u]
    idx = Indexer(rpc, system, db, logs_rpc, int(os.environ.get("PROOFMINT_STEP", "25")),
                  int(os.environ.get("PROOFMINT_CONFIRMATIONS", "0")))
    worker = threading.Thread(target=idx.run, args=(float(os.environ.get("PROOFMINT_INTERVAL", "5")),), daemon=True, name="indexer")
    worker.start()
    api = Api(rpc, system, db)
    threading.Thread(target=api.refresh_forever, daemon=True, name="network-refresh").start()
    threading.Thread(target=watchdog, args=(idx, worker, lambda: api.w3.eth.block_number,
                                            float(os.environ.get("PROOFMINT_WATCHDOG_STALE_SECONDS", "600"))),
                     daemon=True, name="watchdog").start()
    port = int(os.environ.get("PORT", "8080"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), make_handler(api, answer))
    print(f"ProofMint API + web on :{port} (chain {api.cfg['chainId']}, mining {system['ProofMining']})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
