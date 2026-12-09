# Launch and incident runbook

The contracts are immutable and have no admin keys. No incident can be fixed by changing them. The response is
always to observe, communicate, fix the off-chain parts (miner, site, indexer), and as a last resort migrate to
a new deployment with a published announcement.

## Launch day (mining opens 2026-12-09 08:30:00 UTC)

| When | Action |
|---|---|
| T−1 h | `python tools/launch_watch.py --audit`: configuration audit OK; site `/api/config` shows the launch contract |
| T−10 min | Start a miner (packaged or source) on the launch contract; it waits for the opening |
| T+5 min | `launch_watch.py`: epoch 0 opened, first proofs accepted; site shows them under Latest inscriptions |
| T+1 h 10 min | Epoch 0 settles. Confirm the first claims (auto-claim batches every 6 h, or claim on Portfolio), then test lot issue and redeem from a wallet |
| T+1 day | `launch_watch.py --audit`: every proof, challenge, claim, fee and tier re-derived |
| Daily, 2 weeks | `launch_watch.py --audit`; review `/api/anomalies` (work concentration, hashrate jumps) |
| Market opening (2026-12-16 08:30 UTC) | Trade page switches from the countdown to the live market. Place and cancel a small order to confirm |

## Incidents

| Symptom | Likely cause | Response |
|---|---|---|
| Site shows stale data or errors | RPC rate limits, Railway restart | Railway logs (`railway logs`); switch `PROOFMINT_RPC` / `PROOFMINT_LOGS_RPC` to another endpoint or a paid provider; redeploy |
| Miners report "job refresh failed" | Public RPC overloaded | Point miners to another RPC (`PROOFMINT_RPC` environment variable, or `--rpc`); announce it |
| Proofs rejected as stale | Slow RPC or clock drift | Fewer proofs per epoch; another RPC; check the system clock |
| Memory pre-flight refuses | Not enough free memory for the 2 GiB table | Close applications, enlarge the page file, or set `skipPreflight` (at the user's own risk) |
| A miner bug (wrong results, crashes) | Off-chain software | Fix, rebuild with `tools/build_miner.py`, publish a new release with checksums. Contracts reject invalid proofs anyway |
| Unexpected on-chain behaviour | Contract bug | Contracts cannot be changed. Stop recommending the affected action, announce publicly, and if needed prepare a migration (new deployment, snapshot of balances from the audit) |
| Someone mines or trades the retired contracts | Retired v1 opens 2026-12-10 16:46 UTC, v2 2026-12-11 02:39 UTC and v3 2026-12-13 02:39 UTC | Communicate: only `0x74eC…8961` / token `0xa313…eE51` are ProofMint; miner 1.0.0 targets v2, use 1.0.1 |
| Gas wallet drained on a user's PC | Compromised machine | Only gas money is at risk; rewards go to the payout address. The user moves to a clean machine and creates a new gas wallet (delete `proofminer-gas-wallet.env`) |

## Contacts and access

- Railway project `proofmint`, service `proofmint-web` (owner account).
- GitHub `derivativescalculation/Proofmint` (pushes as `derivativescalculation`).
- Treasury and mining-fee wallet `0x23092ad06aFA77eb3e49fBfF9eFc15e364FF7bb6`. Treasury payouts are timelocked for 48 h.
