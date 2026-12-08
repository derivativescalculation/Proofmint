"""Pool end to end on a real local node: TCP pool server, two CPU miners, share verification and
rejections, on-chain proofs, settlement through MiningLots and PoolPayout, Merkle claims by every payee."""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from eth_account import Account
from web3 import Web3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "miner"))
sys.path.insert(0, str(ROOT / "tools"))

import deploy as deploy_tool  # noqa: E402
from pool import merkle  # noqa: E402
from pool.server import Pool  # noqa: E402
from proofminer.chain import Chain  # noqa: E402
from reference.protocol import check, target  # noqa: E402

DEPLOYER = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
OPERATOR = "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d"
ALICE = "0x00000000000000000000000000000000000A11cE"
BOB = "0x0000000000000000000000000000000000000B0b"


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CpuMiner:
    """Minimal pool client mining with the CPU reference (test difficulty is tiny)."""

    def __init__(self, port: int, payout: str):
        self.sock = socket.create_connection(("127.0.0.1", port))
        self.f = self.sock.makefile("rwb")
        self.payout = payout
        self.msgs = []
        self.job = None
        self.wid = None
        self._send({"id": 0, "method": "subscribe", "params": {"payout": payout, "worker": "cpu"}})
        threading.Thread(target=self._read, daemon=True).start()
        for _ in range(100):
            if self.wid is not None and self.job is not None:
                break
            time.sleep(0.05)

    def _send(self, o):
        self.f.write((json.dumps(o) + "\n").encode())
        self.f.flush()

    def _read(self):
        for line in self.f:
            m = json.loads(line)
            if m.get("method") == "job":
                self.job = m["params"]
            elif m.get("id") == 0:
                self.wid = m["result"]["worker_id"]
            else:
                self.msgs.append(m)

    def find(self, start=0) -> int:
        h, d = bytes.fromhex(self.job["header"][2:]), int(self.job["share_difficulty"])
        n = (self.wid << 48) + start
        while not check(h, n, self.job["epoch"], self.job["table_size"], d)[0]:
            n += 1
        return n

    def share(self, nonce: int, epoch=None, mid=1):
        self._send({"id": mid, "method": "share", "params": {"epoch": epoch if epoch is not None else self.job["epoch"], "nonce": str(nonce)}})
        for _ in range(200):
            for m in self.msgs:
                if m.get("id") == mid:
                    self.msgs.remove(m)
                    return m
            time.sleep(0.05)
        raise TimeoutError


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    if not shutil.which("anvil"):
        pytest.skip("anvil required")
    rpc_port, pool_port = _port(), _port()
    proc = subprocess.Popen(["anvil", "--port", str(rpc_port), "--silent"])
    rpc = f"http://127.0.0.1:{rpc_port}"
    w3 = Web3(Web3.HTTPProvider(rpc))
    for _ in range(100):
        if w3.is_connected():
            break
        time.sleep(0.1)
    dep, op = Account.from_key(DEPLOYER), Account.from_key(OPERATOR)
    rec = deploy_tool.deploy(w3, dep, "ci-lots")
    abi = lambda n: json.loads((ROOT / f"miner/proofminer/abi/{n}.json").read_text())
    art = json.loads((ROOT / "contracts/out/PoolPayout.sol/PoolPayout.json").read_text())
    m = w3.eth.contract(rec["ProofMining"], abi=abi("ProofMining"))
    lots_addr = m.functions.lots().call()
    factory = w3.eth.contract(abi=art["abi"], bytecode=art["bytecode"]["object"])
    tx = factory.constructor(rec["ProofToken"], op.address, 100, lots_addr).build_transaction(
        {"from": dep.address, "nonce": w3.eth.get_transaction_count(dep.address), "chainId": w3.eth.chain_id, "gasPrice": w3.eth.gas_price})
    payout_addr = w3.eth.wait_for_transaction_receipt(w3.eth.send_raw_transaction(dep.sign_transaction(tx).raw_transaction))["contractAddress"]
    chain = Chain(rpc, rec["ProofMining"], OPERATOR)
    data = tmp_path_factory.mktemp("pool")
    pool = Pool(chain, payout_addr, 100, op.address, data, start_difficulty=1, chain_submissions_per_epoch=1e12)
    payout_contract = w3.eth.contract(payout_addr, abi=art["abi"])
    loop = asyncio.new_event_loop()

    async def serve():
        server = await asyncio.start_server(pool.handle, "127.0.0.1", pool_port)
        asyncio.ensure_future(pool.refresh_job())
        await server.serve_forever()

    threading.Thread(target=lambda: loop.run_until_complete(serve()), daemon=True).start()
    for _ in range(200):
        if pool.job is not None:
            break
        time.sleep(0.1)
    yield {"w3": w3, "rpc": rpc, "port": pool_port, "pool": pool, "payout": payout_contract, "m": m, "rec": rec,
           "tok": w3.eth.contract(rec["ProofToken"], abi=abi("ProofToken")), "op": op, "data": data}
    proc.terminate()


def test_pool_end_to_end(env):
    pool, w3 = env["pool"], env["w3"]
    a, b = CpuMiner(env["port"], ALICE), CpuMiner(env["port"], BOB)
    assert a.wid != b.wid and a.job["epoch"] == 0

    na = [a.find(), ]
    na.append(a.find(na[-1] - (a.wid << 48) + 1))
    na.append(a.find(na[-1] - (a.wid << 48) + 1))
    nb = b.find()
    for i, n in enumerate(na):
        assert a.share(n, mid=10 + i).get("result", {}).get("accepted")
    assert b.share(nb, mid=20).get("result", {}).get("accepted")

    # rejections
    assert "duplicate" in a.share(na[0], mid=30)["error"]
    assert "range" in a.share(nb, mid=31)["error"]               # bob's nonce is outside alice's range
    assert "stale" in a.share(na[0] + 99, epoch=5, mid=32)["error"]

    for _ in range(100):                                          # on-chain proofs (every share meets d_chain = 1)
        if pool.stats["chain_accepted"] >= 4:
            break
        time.sleep(0.2)
    assert pool.stats["chain_accepted"] == 4
    assert env["m"].functions.workOf(0, env["payout"].address).call() == 4

    w3.provider.make_request("evm_increaseTime", [90])
    w3.provider.make_request("evm_mine", [])
    dist = pool.settle(0, env["payout"])
    assert dist is not None
    reward = int(dist["reward"])
    assert reward == 49 * 10**18                                  # all of epoch 0's 50 PROOF, less the 2% mining fee
    fee = reward * 100 // 10_000
    assert int(dist["fee"]) == fee
    pays = {k: int(v["amount"]) for k, v in dist["payouts"].items()}
    assert pays[Web3.to_checksum_address(ALICE)] == (reward - fee) * 3 // 4
    assert pays[Web3.to_checksum_address(BOB)] == (reward - fee) * 1 // 4
    assert pays[env["op"].address] == fee
    log_bytes = (env["data"] / dist["shareLog"]).read_bytes()
    assert "0x" + hashlib.sha256(log_bytes).hexdigest() == dist["shareLogSha256"]
    assert len(log_bytes.splitlines()) == 4                       # every accepted share is logged

    # every payee claims its own leaf; nothing else can be claimed
    root = bytes.fromhex(dist["root"][2:])
    dep = Account.from_key(DEPLOYER)
    for acct, info in dist["payouts"].items():
        proof = [bytes.fromhex(p[2:]) for p in info["proof"]]
        assert merkle.verify(root, acct, int(info["amount"]), proof)
        fn = env["payout"].functions.claim(dist["round"], acct, int(info["amount"]), proof)
        tx = fn.build_transaction({"from": dep.address, "nonce": w3.eth.get_transaction_count(dep.address),
                                   "chainId": w3.eth.chain_id, "gasPrice": w3.eth.gas_price})
        assert w3.eth.wait_for_transaction_receipt(w3.eth.send_raw_transaction(dep.sign_transaction(tx).raw_transaction))["status"] == 1
        assert env["tok"].functions.balanceOf(acct).call() == int(info["amount"])
    assert env["payout"].functions.outstanding().call() == 0


def test_merkle_tree_matches_contract_verification_rules():
    payouts = {f"0x{i:040x}": i * 10**15 for i in range(1, 8)}
    root, proofs = merkle.build(payouts)
    for a, v in payouts.items():
        assert merkle.verify(root, a, v, proofs[Web3.to_checksum_address(a)])
        assert not merkle.verify(root, a, v + 1, proofs[Web3.to_checksum_address(a)])
