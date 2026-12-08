"""Single-process host for a container platform (Railway): the indexer in a background thread plus the
public API and web app, configured entirely from environment variables.

    PROOFMINT_RPC          JSON-RPC endpoint for reads (required)
    PROOFMINT_LOGS_RPC     comma-separated eth_getLogs endpoints (optional; public BSC seeds don't serve logs)
    PROOFMINT_SYSTEM_JSON  deployment record as inline JSON, or
    PROOFMINT_SYSTEM_FILE  path to it inside the image (e.g. deployments/56-system.json)
    PROOFMINT_DB           SQLite path; put it on a volume (default /data/proofmint-index.db)
    PROOFMINT_CONFIRMATIONS, PROOFMINT_STEP, PROOFMINT_INTERVAL   indexer tuning
    PORT                   HTTP port (set by the platform; default 8080)
    ANTHROPIC_API_KEY      optional; enables the AI mining assistant (built-in rules otherwise)

No private key is needed or read: the service only reads the chain.
"""
from __future__ import annotations

import json
import os
import sys
import threading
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


def main() -> None:
    rpc = env("PROOFMINT_RPC")
    system = load_system()
    db = env("PROOFMINT_DB", "/data/proofmint-index.db")
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    logs_rpc = [u for u in os.environ.get("PROOFMINT_LOGS_RPC", "").split(",") if u]
    idx = Indexer(rpc, system, db, logs_rpc, int(os.environ.get("PROOFMINT_STEP", "25")),
                  int(os.environ.get("PROOFMINT_CONFIRMATIONS", "0")))
    threading.Thread(target=idx.run, args=(float(os.environ.get("PROOFMINT_INTERVAL", "5")),), daemon=True, name="indexer").start()
    api = Api(rpc, system, db)
    threading.Thread(target=api.refresh_forever, daemon=True, name="network-refresh").start()
    port = int(os.environ.get("PORT", "8080"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), make_handler(api, answer))
    print(f"ProofMint API + web on :{port} (chain {api.cfg['chainId']}, mining {system['ProofMining']})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
