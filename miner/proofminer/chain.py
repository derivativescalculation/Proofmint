"""ProofMining contract client.

The miner never needs the beneficiary's private key: rewards are bound to the beneficiary address
inside the PoW header. A separate low-value "submitter" key only pays gas for submit/claim
transactions. Never use a wallet holding real funds as the submitter key.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from eth_account import Account
from web3 import Web3
from web3.exceptions import TimeExhausted
from web3.middleware import ExtraDataToPOAMiddleware

from reference.protocol import job_header

ABI_DIR = Path(__file__).with_name("abi")
SUBMIT_GAS = 1_400_000


@dataclass
class Job:
    """One epoch's job for one beneficiary. The header also commits to the difficulty, so it is derived per
    difficulty: pick the difficulty first, then hash `header(difficulty)` and submit with that difficulty."""
    epoch: int
    challenge: bytes
    min_difficulty: int
    epoch_end: int
    chain_id: int
    contract: str
    beneficiary: str
    tip_bps: int

    def header(self, difficulty: int) -> bytes:
        return _header(self.chain_id, self.contract, self.epoch, self.challenge, self.beneficiary, self.tip_bps, difficulty)


@lru_cache(maxsize=256)
def _header(chain_id, contract, epoch, challenge, beneficiary, tip_bps, difficulty) -> bytes:
    return job_header(chain_id, contract, epoch, challenge, beneficiary, tip_bps, difficulty)


class Chain:
    def __init__(self, rpc: str, contract: str, submitter_key: str | None = None, block_tag: str = "auto"):
        self.w3 = Web3(Web3.HTTPProvider(rpc, request_kwargs={"timeout": 30}))
        # BSC headers carry validator data in extraData (217+ bytes); accept it as web3 does for POA chains.
        self.w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
        if not self.w3.is_connected():
            raise ConnectionError(f"cannot reach RPC {rpc}")
        self.address = Web3.to_checksum_address(contract)
        self.mining = self.w3.eth.contract(self.address, abi=json.loads((ABI_DIR / "ProofMining.json").read_text()))
        token = self.mining.functions.token().call()
        self.token = self.w3.eth.contract(token, abi=json.loads((ABI_DIR / "ProofToken.json").read_text()))
        lots_addr = self.mining.functions.lots().call() if any(x.get("name") == "lots" for x in self.mining.abi) else None
        self.lots = (self.w3.eth.contract(lots_addr, abi=json.loads((ABI_DIR / "MiningLots.json").read_text()))
                     if lots_addr and int(lots_addr, 16) != 0 else None)
        self.chain_id = self.w3.eth.chain_id
        # On BSC (56 mainnet, 97 testnet) jobs are read at the fast-finality "finalized" tag, so a
        # challenge we mine against can't be reorganized away.
        self.block_tag = ("finalized" if self.chain_id in (56, 97) else "latest") if block_tag == "auto" else block_tag
        self._send_lock = threading.Lock()
        self.account = Account.from_key(submitter_key) if submitter_key else None
        f = self.mining.functions
        self.table_size = f.tableSize().call()
        self.epoch_length = f.epochLength().call()
        self.grace = f.submissionGrace().call()
        self.genesis = f.genesis().call()

    # -- reads -----------------------------------------------------------------------------------
    def read_at(self, fn):
        """Calls `fn` at the job block. A literal "finalized" tag fails on public BSC seed nodes
        ("missing trie node") although the same block is served by number, so the tag is resolved to a
        number here; if that backend lacks the block, it retries a couple of blocks earlier."""
        if self.block_tag != "finalized":
            return fn.call(block_identifier=self.block_tag)
        latest = self.w3.eth.block_number
        try:
            n = min(self.w3.eth.get_block("finalized")["number"], latest)
        except Exception:
            n = latest - 2
        last_exc = None
        for back in (0, 2, 4):
            try:
                return fn.call(block_identifier=n - back)
            except Exception as exc:  # pruned or not-yet-synced backend behind a load balancer
                last_exc = exc
        raise last_exc

    def started(self) -> bool:
        return self.read_at(self.mining.functions.started())

    def current_epoch(self) -> int:
        """Epoch by the latest block's clock, or -1 before the announced start time."""
        now = self.now()
        return -1 if now < self.genesis else (now - self.genesis) // self.epoch_length

    def last_opened(self) -> int:
        return self.read_at(self.mining.functions.lastOpenedEpoch())

    def job(self, beneficiary: str, tip_bps: int) -> Job:
        f = self.mining.functions
        epoch = self.last_opened()
        challenge, min_diff = self.read_at(f.epochState(epoch))[:2]  # (newer contracts append fields)
        job = Job(epoch, challenge, min_diff, f.epochEnd(epoch).call(), self.chain_id, self.address, beneficiary, tip_bps)
        if self.read_at(f.jobHeader(epoch, beneficiary, tip_bps, min_diff)) != job.header(min_diff):
            raise RuntimeError("contract job header differs from the independent reference computation")
        return job

    def read_block(self):
        """The block number (or tag) that job reads use. Resolved once per refresh to save round trips."""
        if self.block_tag != "finalized":
            return self.block_tag
        latest = self.w3.eth.block_number
        try:
            return min(self.w3.eth.get_block("finalized")["number"], latest)
        except Exception:
            return latest - 2

    def _call_at(self, fn, blk):
        if not isinstance(blk, int):
            return fn.call(block_identifier=blk)
        last_exc = None
        for back in (0, 2, 4):
            try:
                return fn.call(block_identifier=blk - back)
            except Exception as exc:
                last_exc = exc
        raise last_exc

    def job_snapshot(self, beneficiaries: list[str], tip_bps: int, verified_epoch: int | None = None) -> dict[str, Job] | None:
        """All jobs for one refresh with few round trips: started, lastOpenedEpoch and epochState at one block;
        headers computed locally. The contract's jobHeader is cross-checked once per new epoch."""
        f = self.mining.functions
        blk = self.read_block()
        if not self._call_at(f.started(), blk):
            return None
        epoch = self._call_at(f.lastOpenedEpoch(), blk)
        challenge, min_diff = self._call_at(f.epochState(epoch), blk)[:2]
        end = self.genesis + (epoch + 1) * self.epoch_length
        jobs = {}
        for b in beneficiaries:
            job = Job(epoch, challenge, min_diff, end, self.chain_id, self.address, b, tip_bps)
            if verified_epoch != epoch and self._call_at(f.jobHeader(epoch, b, tip_bps, min_diff), blk) != job.header(min_diff):
                raise RuntimeError("contract job header differs from the independent reference computation")
            jobs[b] = job
        return jobs

    def now(self) -> int:
        return self.w3.eth.get_block("latest")["timestamp"]

    def work_of(self, epoch: int, account: str) -> int:
        return self.mining.functions.workOf(epoch, account).call()

    def pending_reward(self, epoch: int, account: str) -> int:
        return self.mining.functions.pendingReward(epoch, account).call()

    def balance(self, account: str) -> int:
        return self.token.functions.balanceOf(account).call()

    def claimable_epochs(self, account: str, lookback: int = 500) -> list[int]:
        f = self.mining.functions
        now, out = self.now(), []
        last = self.last_opened()
        for e in range(max(0, last - lookback), last + 1):
            if now >= f.epochEnd(e).call() + self.grace and not f.claimed(e, account).call() and f.workOf(e, account).call():
                out.append(e)
        return out

    # -- writes ----------------------------------------------------------------------------------
    def _send(self, fn, gas: int) -> dict:
        if self.account is None:
            raise RuntimeError("a submitter key is required to send transactions")
        with self._send_lock:  # one key, one nonce sequence: never send two transactions concurrently
            tx = fn.build_transaction(
                {
                    "from": self.account.address,
                    "nonce": self.w3.eth.get_transaction_count(self.account.address, "pending"),
                    "gas": gas,
                    "gasPrice": self.w3.eth.gas_price,
                    "chainId": self.chain_id,
                }
            )
            signed = self.account.sign_transaction(tx)
            tx_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
            return self.wait_receipt(tx_hash)

    def wait_receipt(self, tx_hash, timeout: float = 180) -> dict:
        """Waits for a receipt, retrying transient RPC errors: some endpoints answer a lookup of a just-sent
        transaction with an error instead of "not found", and the transaction is already on its way."""
        deadline = time.time() + timeout
        while True:
            try:
                return self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=max(1.0, deadline - time.time()))
            except TimeExhausted:
                raise
            except Exception:
                if time.time() >= deadline:
                    raise
                time.sleep(1.0)

    def open_epoch(self) -> dict:
        return self._send(self.mining.functions.openEpoch(), 200_000)

    def submit(self, epoch: int, beneficiary: str, tip_bps: int, nonce: int, difficulty: int) -> dict:
        return self._send(self.mining.functions.submit(epoch, beneficiary, tip_bps, nonce, difficulty), SUBMIT_GAS)

    # -- mining lots (owner actions; sign with the beneficiary's own key) ---------------------------
    def lots_status(self, account: str) -> dict:
        f = self.lots.functions
        return {"lotSize": f.lotSize().call(), "progress": f.progress(account).call(), "credited": f.credited(account).call(),
                "consumed": f.consumed(account).call(), "lotsHeld": f.balanceOf(account).call(),
                "proofBalance": self.balance(account)}

    def issue_lots(self, max_lots: int) -> dict:
        return self._send(self.lots.functions.issueLots(max_lots), 80_000 + 110_000 * min(max_lots, 200))

    def withdraw_entitlement(self, amount: int, to: str) -> dict:
        return self._send(self.lots.functions.withdraw(amount, to), 120_000)

    def redeem_lots(self, ids: list[int]) -> dict:
        return self._send(self.lots.functions.redeemMany(ids), 60_000 + 70_000 * len(ids))

    def claim_many(self, epochs: list[int], account: str) -> dict:
        fn = self.mining.functions.claimMany(epochs, account)
        try:  # claim cost depends on the deployment (lots, mining fee, first-time holders): estimate it
            gas = int(fn.estimate_gas({"from": self.account.address}) * 1.3)
        except Exception:
            gas = 150_000 + 150_000 * len(epochs)
        return self._send(fn, gas)
