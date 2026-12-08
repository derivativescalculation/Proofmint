"""Pool mining client: speaks the ProofMint pool protocol (JSON lines over TCP) with the same GPU engines."""
from __future__ import annotations

import json
import secrets
import socket
import threading
import time

from reference.protocol import check, target

PREFIX_SHIFT = 48


class PoolConnection:
    def __init__(self, url: str, payout: str, worker: str, log=print):
        host, port = url.rsplit(":", 1)
        self.sock = socket.create_connection((host, int(port)), timeout=30)
        self.file = self.sock.makefile("rwb")
        self.log = log
        self.lock = threading.Lock()
        self.job = None
        self.job_version = 0
        self.accepted = self.rejected = 0
        self.next_id = 1
        self.worker_id = None
        self._send({"id": 0, "method": "subscribe", "params": {"payout": payout, "worker": worker}})
        threading.Thread(target=self._reader, daemon=True).start()
        for _ in range(300):
            if self.worker_id is not None and self.job is not None:
                break
            time.sleep(0.1)
        if self.worker_id is None:
            raise ConnectionError("pool did not answer the subscription")

    def _send(self, obj) -> None:
        with self.lock:
            self.file.write((json.dumps(obj) + "\n").encode())
            self.file.flush()

    def _reader(self) -> None:
        for line in self.file:
            msg = json.loads(line)
            if msg.get("method") == "job":
                p = msg["params"]
                self.job = {"epoch": p["epoch"], "header": bytes.fromhex(p["header"][2:]), "table_size": p["table_size"],
                            "difficulty": int(p["share_difficulty"])}
                self.job_version += 1
            elif msg.get("id") == 0 and "result" in msg:
                self.worker_id = msg["result"]["worker_id"]
            elif "result" in msg:
                self.accepted += 1
            elif "error" in msg:
                self.rejected += 1
                self.log(f"  share rejected: {msg['error']}")

    def submit_share(self, epoch: int, nonce: int) -> None:
        self._send({"id": self.next_id, "method": "share", "params": {"epoch": epoch, "nonce": str(nonce)}})
        self.next_id += 1


def mine_pool(engine, conn: PoolConnection, duration: float, log=print, status_every: float = 30) -> None:
    epoch, version = None, -1
    nonce = (conn.worker_id << PREFIX_SHIFT) | secrets.randbits(40)
    t0 = last = time.time()
    hashes = found = 0
    while duration <= 0 or time.time() - t0 < duration:
        job = conn.job
        if conn.job_version != version:
            version = conn.job_version
            if job["epoch"] != epoch:
                epoch = job["epoch"]
                log(f"pool job: epoch {epoch}, share difficulty {job['difficulty']:,}; table {engine.build_table(epoch, log=log):.2f}s")
            else:
                log(f"pool job: share difficulty now {job['difficulty']:,}")
        r = engine.search(job["header"], target(job["difficulty"]), nonce)
        nonce += r.hashes
        hashes += r.hashes
        for n in r.nonces:
            if check(job["header"], n, job["epoch"], job["table_size"], job["difficulty"])[0]:  # CPU re-check
                conn.submit_share(job["epoch"], n)
                found += 1
        if time.time() - last > status_every:
            last = time.time()
            log(f"{hashes / (last - t0) / 1e6:6.2f} MH/s | shares found {found} accepted {conn.accepted} rejected {conn.rejected}")
