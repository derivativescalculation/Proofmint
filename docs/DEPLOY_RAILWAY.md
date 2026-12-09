# Hosting on Railway

**Live:** https://proofmint.io (custom domain; www.proofmint.io and https://proofmint-web-production.up.railway.app serve the same site). It runs Railway project `proofmint`, service
`proofmint-web`, on the BSC mainnet launch contracts (`deployments/56-system.json`). The earlier tPROOF preview
(`deployments/56-preview-system.json`) is no longer served.

ProofMint's public site runs on [Railway](https://railway.com). One service serves the web app, the
public API and the indexer from a single container. The service only reads the chain: it never holds a
private key.

| Service | What it runs | Railway pieces |
|---|---|---|
| `proofmint-web` | `python -m indexer.serve`: indexer thread, `/api/*`, web app (`web/`) | Dockerfile build, one volume, public domain |
| `proofmint-pool` (optional, E4) | `pool/server.py` (Stratum-like JSON lines over TCP) | TCP proxy, volume for shares, operator key as a sealed variable |

The repository root holds the files Railway uses:

- `Dockerfile` builds the image (`python:3.12-slim`, non-root user, `indexer/requirements.txt`).
- `railway.json` sets the Dockerfile builder, the start command, a health check on `/api/config` and the restart policy.
- `.dockerignore` keeps `.env`, keys, contracts, tests and local databases out of the image.

The live service runs with:
`PROOFMINT_RPC=https://bsc-dataseed.bnbchain.org`, `PROOFMINT_LOGS_RPC=https://bsc-rpc.publicnode.com`,
`PROOFMINT_STEP=5000`, `PROOFMINT_CONFIRMATIONS=15`, `PROOFMINT_SYSTEM_FILE=deployments/56-system.json`, `PROOFMINT_DB=/data/proofmint-launch-v4.db`,
`RAILWAY_RUN_UID=0`, and a volume at `/data`.

On Windows, set variables containing `/` paths from PowerShell or the dashboard. Git Bash rewrites `/data/...` into a
Windows path.

## 1. Create the service

```sh
railway login
railway init                # new project, e.g. "proofmint"
railway up                  # builds from the Dockerfile and deploys
```

Or connect the GitHub repository in the Railway dashboard (New → GitHub repo). Each push to `main` then
redeploys.

## 2. Variables

Set these in the service's Variables tab, or with `railway variables --set KEY=VALUE`.

| Variable | Required | Value |
|---|---|---|
| `PROOFMINT_RPC` | yes | BSC JSON-RPC for reads. A paid provider is recommended. |
| `PROOFMINT_LOGS_RPC` | mainnet: yes | Comma-separated endpoints that serve `eth_getLogs`. Public BSC seed nodes do not. As of 2026-12-08 `https://bsc-rpc.publicnode.com` serves up to 10,000 blocks per query (with `PROOFMINT_STEP=5000`, the tPROOF history indexes in under 2 minutes). 1rpc (50 blocks) and Tatum (100 blocks) are too slow for history. A paid provider is still recommended for launch. |
| `PROOFMINT_SYSTEM_FILE` | one of these two | Deployment record in the image, e.g. `deployments/56-system.json` |
| `PROOFMINT_SYSTEM_JSON` | | The same record as inline JSON |
| `PROOFMINT_DB` | yes | `/data/proofmint-index.db` (on the volume) |
| `RAILWAY_RUN_UID` | yes, with a volume | `0`. Railway mounts volumes as root, and the image runs as a non-root user. |
| `PROOFMINT_CONFIRMATIONS` | no | Extra blocks behind the head (default 0; on BSC the indexer already follows `finalized`) |
| `PROOFMINT_STEP` / `PROOFMINT_INTERVAL` | no | `eth_getLogs` window (default 25) and poll interval in seconds (default 5) |
| `ANTHROPIC_API_KEY` | no | Turns on AI answers in the mining assistant. Mark it sealed. Without it, the built-in rules answer. |

Do not set `PORT`. Railway provides it.

## 3. Volume

Add a volume to the service, mounted at `/data`. The SQLite index lives there and survives redeploys. If
the volume is lost, the indexer rebuilds it from the chain. Every row can be re-derived from on-chain
logs.

## 4. Domain

Settings → Networking: generate a `*.up.railway.app` domain, or add your own domain and the CNAME record
that Railway shows.

## 5. Check the deployment

```sh
curl https://<domain>/api/config     # chain id and contract addresses must match the deployment record
curl https://<domain>/api/network
```

Open the site. Then compare the contract addresses on the Network page with the published deployment
record and BscScan.

## Pool service (when E4 is decided)

The pool server only coordinates. It needs no GPU, because miners do the hashing on their own hardware.
Add a second service from the same repository and set its start command to:

```sh
python -m pool.server --rpc $PROOFMINT_RPC --contract <ProofMining> --payout <PoolPayout> --port 3333 --data /data/pool
```

- Enable a TCP proxy on port 3333. Miners connect with `python -m proofminer pool --url <proxy host>:<proxy port> --payout <address>`.
- Set `PROOFMINT_POOL_KEY` as a sealed variable. This is the key that submits proofs and posts payout roots, and it never goes in the repository. Fund it only with gas money.
- Mount a volume at `/data` for share accounting.

The pool image also needs the miner package and the pool's own dependencies, so it uses its own Dockerfile.
That Dockerfile is added under item B4/E4.

## Local check of the same image

```sh
docker build -t proofmint-web .
docker run -p 8080:8080 -e PROOFMINT_RPC=http://host.docker.internal:8545 \
  -e PROOFMINT_SYSTEM_FILE=deployments/31337-system.json -v pm-data:/data proofmint-web
```

`tests/test_indexer_api.py::test_container_entrypoint_indexes_and_serves` tests the same entrypoint
against a local chain with the full system deployed.
