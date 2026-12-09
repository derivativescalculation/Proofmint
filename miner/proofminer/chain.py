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

import requests
from eth_account import Account
from web3 import Web3
from web3.exceptions import ContractLogicError, TimeExhausted, TransactionNotFound
from web3.middleware import ExtraDataToPOAMiddleware

from reference.protocol import job_header

from .safety import mask_url, register_url, scrub

ABI_DIR = Path(__file__).with_name("abi")
SUBMIT_GAS = 1_400_000

SHARED_KEY_WARNING = ("WARNING: this gas wallet seems to be used by another miner; use one gas wallet per PC. If you "
                      "copied the miner folder from another PC, delete proofminer-gas-wallet.env in the copy and start "
                      "it again so it creates its own gas wallet.")

# Node answers, lowercased, that mean "this exact transaction is already in the pool" ...
_KNOWN = ("already known", "already imported", "known transaction", "alreadyknown")
# ... or "this nonce is taken" (mined, or another transaction with it is pending).
_NONCE_USED = ("nonce too low", "nonce is too low", "replacement transaction underpriced", "nonce has already been used")
# Network or provider trouble that is worth retrying.
_TRANSIENT = ("timeout", "timed out", "connection", "temporarily", "unavailable", "rate limit", "too many requests",
              "429", "502", "503", "504", "limit exceeded", "busy", "reset by peer", "try again", "eof occurred")


class NothingToClaim(RuntimeError):
    """Every requested epoch is already claimed on-chain."""


class ClaimWouldRevert(RuntimeError):
    """Gas estimation reverts for every remaining epoch, so no transaction was sent."""


class _NonceRetry(Exception):
    """The nonce was taken by another sender; retry with the resynchronised nonce."""


def _err_text(exc: BaseException) -> str:
    return str(exc).lower()


def is_transient(exc: BaseException) -> bool:
    if isinstance(exc, (_NonceRetry, requests.exceptions.ConnectionError, requests.exceptions.Timeout,
                        ConnectionError, TimeoutError)):
        return True
    if isinstance(exc, ContractLogicError):
        return False
    return any(h in _err_text(exc) for h in _TRANSIENT)


def is_revert(exc: BaseException) -> bool:
    return isinstance(exc, ContractLogicError) or "revert" in _err_text(exc)


class Sender:
    """Signs and sends transactions for one gas key, one at a time.

    - The nonce is tracked locally (initialised from the node's `pending` count), because load-balanced public
      endpoints often answer `pending` from a node that has not seen the previous transaction yet.
    - Network errors are retried with backoff until `deadline` (local clock), with the same signed transaction.
    - "already known" means an earlier attempt reached the node; "nonce too low" is resolved by looking up the
      transactions this call signed by hash, then resynchronising the nonce.
    - A nonce that moves without us means another process uses the same key: `on_warning` is called.
    """

    RETRY_S = 60.0          # default retry budget for sends without a deadline
    BACKOFF_MAX_S = 15.0
    WARN_EVERY_S = 600.0

    def __init__(self, w3, account, chain_id: int, on_warning=None, sleep=time.sleep):
        self.w3, self.account, self.chain_id = w3, account, chain_id
        self.lock = threading.Lock()
        self.on_warning = on_warning or (lambda msg: print(msg, flush=True))
        self.sleep = sleep
        self._nonce: int | None = None     # next nonce we will use
        self._maybe_used: set[int] = set() # nonces whose send failed ambiguously (may have reached the node)
        self._last_warn = 0.0
        self.shared_key_warnings = 0
        self.retries = 0

    # -- nonce bookkeeping -----------------------------------------------------------------------
    def _expected(self) -> int:
        return max([self._nonce or 0] + [n + 1 for n in self._maybe_used])

    def _warn_shared(self) -> None:
        self.shared_key_warnings += 1
        if time.time() - self._last_warn >= self.WARN_EVERY_S:
            self._last_warn = time.time()
            self.on_warning(SHARED_KEY_WARNING)

    def _next_nonce(self) -> int:
        on_chain = self.w3.eth.get_transaction_count(self.account.address, "pending")
        if self._nonce is None:
            self._nonce = on_chain
        else:
            if on_chain > self._expected():
                self._warn_shared()
            self._nonce = max(self._nonce, on_chain)
        return self._nonce

    def _used(self, nonce: int) -> None:
        self._nonce = max(self._nonce or 0, nonce + 1)
        self._maybe_used = {n for n in self._maybe_used if n > nonce}

    def check_shared_key(self) -> bool:
        """Periodic check between sends: a mined nonce beyond what this process sent means another sender.
        Returns True if that was detected now."""
        if self.account is None or not self.lock.acquire(blocking=False):
            return False
        try:
            if self._nonce is None:
                return False
            mined = self.w3.eth.get_transaction_count(self.account.address, "latest")
            if mined > self._expected():
                self._warn_shared()
                self._nonce = mined
                self._maybe_used.clear()
                return True
            return False
        finally:
            self.lock.release()

    def _known(self, tx_hash) -> bool:
        """True if the node has this transaction, mined or pending."""
        for get in (self.w3.eth.get_transaction_receipt, self.w3.eth.get_transaction):
            try:
                if get(tx_hash):
                    return True
            except TransactionNotFound:
                pass
            except Exception:  # some endpoints error instead of "not found"
                pass
        return False

    # -- sending ---------------------------------------------------------------------------------
    def _send_once(self, fn, gas: int, st: dict):
        for n, h in reversed(st["signed"]):  # retry: an earlier attempt may have reached the node after all
            if self._known(h):
                self._used(n)
                return h
        nonce = self._next_nonce()
        if st.get("gas_price") is None:
            st["gas_price"] = self.w3.eth.gas_price
        tx = fn.build_transaction({"from": self.account.address, "nonce": nonce, "gas": gas,
                                   "gasPrice": st["gas_price"], "chainId": self.chain_id})
        signed = self.account.sign_transaction(tx)
        st["signed"].append((nonce, signed.hash))
        try:
            self.w3.eth.send_raw_transaction(signed.raw_transaction)
        except Exception as exc:
            msg = _err_text(exc)
            if any(h in msg for h in _KNOWN):
                pass  # an earlier attempt of this exact transaction already reached the node
            elif any(h in msg for h in _NONCE_USED):
                for n, h in reversed(st["signed"]):  # one of our own earlier attempts may hold the nonce
                    if self._known(h):
                        self._used(n)
                        return h
                # Not ours: another sender used this nonce. Resync and try again with the next free nonce.
                self._warn_shared()
                self._nonce = max(nonce + 1, self.w3.eth.get_transaction_count(self.account.address, "pending"))
                raise _NonceRetry(str(exc)) from exc
            else:
                if is_transient(exc):
                    self._maybe_used.add(nonce)
                raise
        self._used(nonce)
        return signed.hash

    def send(self, fn, gas: int, deadline: float | None = None) -> dict:
        """Sends `fn` and waits for its receipt. Transient errors are retried until `deadline` (time.time())."""
        if self.account is None:
            raise RuntimeError("a submitter key is required to send transactions")
        deadline = time.time() + self.RETRY_S if deadline is None else deadline
        with self.lock:  # one key, one nonce sequence: never send two transactions concurrently
            st, delay = {"gas_price": None, "signed": []}, 1.0
            while True:
                try:
                    tx_hash = self._send_once(fn, gas, st)
                    break
                except Exception as exc:
                    if not is_transient(exc) or time.time() + delay > deadline:
                        raise
                    self.retries += 1
                    self.sleep(delay)
                    delay = min(delay * 2, self.BACKOFF_MAX_S)
            try:
                return self.wait_receipt(tx_hash)
            except TimeExhausted:
                self._nonce = None  # not mined in time: it may have been dropped, so resync from the node
                raise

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
    def __init__(self, rpc: str, contract: str, submitter_key: str | None = None, block_tag: str = "auto",
                 on_warning=None):
        register_url(rpc)  # never print the full URL: provider URLs often contain an API key
        self.rpc_display = mask_url(rpc)
        self.w3 = Web3(Web3.HTTPProvider(rpc, request_kwargs={"timeout": 30}))
        # BSC headers carry validator data in extraData (217+ bytes); accept it as web3 does for POA chains.
        self.w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
        if not self.w3.is_connected():
            raise ConnectionError(f"cannot reach RPC {self.rpc_display}")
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
        self.account = Account.from_key(submitter_key) if submitter_key else None
        self.sender = Sender(self.w3, self.account, self.chain_id, on_warning)
        self._send_lock = self.sender.lock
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
    def _send(self, fn, gas: int, deadline: float | None = None) -> dict:
        return self.sender.send(fn, gas, deadline)

    def wait_receipt(self, tx_hash, timeout: float = 180) -> dict:
        return self.sender.wait_receipt(tx_hash, timeout)

    def set_warning_handler(self, fn) -> None:
        self.sender.on_warning = fn

    def check_shared_key(self) -> bool:
        return self.sender.check_shared_key()

    def gas_balance(self) -> int:
        """BNB balance of the gas wallet (wei)."""
        return self.w3.eth.get_balance(self.account.address)

    def submit_cost(self) -> int:
        """Balance the node requires to accept one submit: gas limit times the current gas price (wei)."""
        return SUBMIT_GAS * self.w3.eth.gas_price

    def epoch_opened(self, epoch: int) -> bool:
        """Whether `epoch` is already opened at the latest block (the job reads lag behind at 'finalized')."""
        f = self.mining.functions
        return bool(f.started().call(block_identifier="latest")) and f.lastOpenedEpoch().call(block_identifier="latest") >= epoch

    def open_epoch(self, deadline: float | None = None) -> dict:
        return self._send(self.mining.functions.openEpoch(), 200_000, deadline)

    def submit(self, epoch: int, beneficiary: str, tip_bps: int, nonce: int, difficulty: int,
               deadline: float | None = None) -> dict:
        return self._send(self.mining.functions.submit(epoch, beneficiary, tip_bps, nonce, difficulty), SUBMIT_GAS, deadline)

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

    def _claim_gas(self, epochs: list[int], account: str) -> int:
        """Gas for claimMany (cost depends on lots, mining fee, first-time holders). Raises on a revert; falls
        back to a formula only when the estimate fails for another reason (network)."""
        fn = self.mining.functions.claimMany(epochs, account)
        try:
            return int(fn.estimate_gas({"from": self.account.address}) * 1.3)
        except Exception as exc:
            if is_revert(exc):
                raise
            return 150_000 + 150_000 * len(epochs)

    def claim_many(self, epochs: list[int], account: str) -> dict:
        """Claims `epochs` for `account`. A transaction expected to fail is never sent: if the estimate reverts,
        epochs already claimed on-chain are dropped, then any epoch that reverts on its own. Raises NothingToClaim
        or ClaimWouldRevert when nothing is left."""
        f = self.mining.functions
        epochs = list(epochs)
        try:
            gas = self._claim_gas(epochs, account)
        except Exception as exc:
            if not is_revert(exc):
                raise
            epochs = [e for e in epochs if not f.claimed(e, account).call()]
            if not epochs:
                raise NothingToClaim(f"all requested epochs are already claimed for {account}") from exc
            try:
                gas = self._claim_gas(epochs, account)
            except Exception as exc2:
                if not is_revert(exc2):
                    raise
                ok = []
                for e in epochs:
                    try:
                        self._claim_gas([e], account)
                        ok.append(e)
                    except Exception:
                        pass
                if not ok:
                    raise ClaimWouldRevert(f"claiming epochs {epochs} for {account} would fail "
                                           f"({scrub(str(exc2))[:160]}); no transaction sent") from exc2
                epochs = ok
                gas = self._claim_gas(epochs, account)
        return self._send(f.claimMany(epochs, account), gas)
