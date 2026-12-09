"""Read-only BNB Smart Chain MAINNET checks. Nothing is signed, broadcast, deployed or minted.

    python tools/mainnet_readonly_checks.py [--out deployments/56-readonly.json]

Uses eth_call / eth_estimateGas with state overrides: compiled contract code is placed in the node's
simulation layer only, so the real BSC client (not a local EVM) executes our verifier and submit().
Checks:
  1. chain identity (chain id + genesis on two independent operators), gas price, block gas limit, finality lag
  2. BLAKE2b precompile 0x09 vs hashlib
  3. Autolykos v2 verifier on the BSC client: all shared vectors (incl. Ergo's), gas per verification
  4. ProofMining submit() on the BSC client: valid proof accepted, duplicate / insufficient work / unopened
     epoch rejected with the exact custom error, real gas for first and repeat proofs and openEpoch
  5. deployment gas (eth_estimateGas of the creation transaction) and cost at the current gas price
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import time
import urllib.request
from pathlib import Path

import rlp
from eth_abi import encode
from eth_utils import keccak, to_checksum_address
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from deploy import DEFAULT_IDENTITY, FIELDS, PRESETS  # noqa: E402
from reference.protocol import check, job_header  # noqa: E402

RPCS = ["https://bsc-dataseed.bnbchain.org", "https://bsc-dataseed1.defibit.io"]
GENESIS = "0x0d21840abff46b96c84b2ac9e10e4f5cdaeb5693cb665db62a2f3b02d2d57b5b"
DEPLOYER = "0x23092ad06aFA77eb3e49fBfF9eFc15e364FF7bb6"   # public address only; no key is loaded
BENEFICIARY = "0x000000000000000000000000000000000000bEEF"
HARNESS_AT = "0x00000000000000000000000000000000000a1701"


def web3(url: str) -> Web3:
    w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 60}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
    return w3


def raw(w3: Web3, method: str, params: list):
    r = w3.provider.make_request(method, params)
    if "error" in r:
        raise RuntimeError(r["error"])
    return r["result"]


def slot(*keys: int | bytes | str, base: int) -> str:
    """Solidity mapping slot keccak(key . base), nested left to right."""
    s = base
    for k in keys:
        kb = bytes.fromhex(k[2:].rjust(64, "0")) if isinstance(k, str) else (k if isinstance(k, bytes) else k.to_bytes(32, "big"))
        s = int.from_bytes(keccak(kb.rjust(32, b"\0") + s.to_bytes(32, "big")), "big")
    return hex(s)


def word(x: int | bytes) -> str:
    return "0x" + (x.to_bytes(32, "big") if isinstance(x, int) else x.rjust(32, b"\0")).hex()


def err_selector(name: str) -> str:
    return "0x" + keccak(f"{name}()".encode())[:4].hex()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=ROOT / "deployments/56-readonly.json")
    args = ap.parse_args()
    out: dict = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "signedOrBroadcast": False}
    ok = True

    def result(name, cond, detail):
        nonlocal ok
        ok &= bool(cond)
        print(f"  [{'ok' if cond else 'FAIL'}] {name}: {detail}")
        out.setdefault("checks", []).append({"name": name, "ok": bool(cond), "detail": detail})

    print("1. chain identity and conditions")
    w3s = [web3(u) for u in RPCS]
    for u, w in zip(RPCS, w3s):
        result(f"identity {u}", w.eth.chain_id == 56 and "0x" + w.eth.get_block(0)["hash"].hex().removeprefix("0x") == GENESIS,
               f"chain {w.eth.chain_id}")
    w3 = w3s[0]
    latest, fin = w3.eth.get_block("latest"), w3.eth.get_block("finalized")
    gas_price = w3.eth.gas_price
    out["chain"] = {"block": latest["number"], "gasLimit": latest["gasLimit"], "gasPriceWei": gas_price,
                    "finalizedLagBlocks": latest["number"] - fin["number"],
                    "blockTimeS": round((latest["timestamp"] - w3.eth.get_block(latest["number"] - 200)["timestamp"]) / 200, 3)}
    print(f"  block {latest['number']}, gas limit {latest['gasLimit']:,}, gas price {gas_price / 1e9} gwei, "
          f"finalized lag {out['chain']['finalizedLagBlocks']} blocks, ~{out['chain']['blockTimeS']} s/block")
    try:
        price = float(json.load(urllib.request.urlopen("https://api.binance.com/api/v3/ticker/price?symbol=BNBUSDT", timeout=20))["price"])
    except Exception:
        price = None
    out["bnbUsd"] = price
    print(f"  BNB/USDT {price}")

    print("2. BLAKE2b precompile")
    h = [0x6a09e667f3bcc908 ^ 0x01010040, 0xbb67ae8584caa73b, 0x3c6ef372fe94f82b, 0xa54ff53a5f1d36f1,
         0x510e527fade682d1, 0x9b05688c2b3e6c1f, 0x1f83d9abfb41bd6b, 0x5be0cd19137e2179]
    data = struct.pack(">I", 12) + b"".join(struct.pack("<Q", x) for x in h) + b"abc".ljust(128, b"\0") + struct.pack("<QQ", 3, 0) + b"\x01"
    got = raw(w3, "eth_call", [{"to": "0x" + "0" * 39 + "9", "data": "0x" + data.hex()}, "latest"])
    result("precompile 0x09", got[2:] == hashlib.blake2b(b"abc").hexdigest(), "BLAKE2b-512('abc') matches hashlib")

    print("3. Autolykos v2 verifier executed by the BSC client (state override)")
    harness = json.loads((ROOT / "contracts/out/Autolykos2.t.sol/Autolykos2Harness.json").read_text())
    hcode = harness["deployedBytecode"]["object"]
    vectors = json.loads((ROOT / "vectors/autolykos2.json").read_text())["vectors"]
    sel = keccak(b"hit(bytes32,uint64,uint32,uint32)")[:4]
    for v in vectors:
        calldata = sel + encode(["bytes32", "uint64", "uint32", "uint32"], [bytes.fromhex(v["msg"][2:]), int(v["nonce"]), v["height"], v["n"]])
        res = raw(w3, "eth_call", [{"to": HARNESS_AT, "data": "0x" + calldata.hex()}, "latest", {HARNESS_AT: {"code": hcode}}])
        result(f"vector {v['label']}", int(res, 16) == int(v["hit"], 16), "BSC node hit == expected")
    calldata = sel + encode(["bytes32", "uint64", "uint32", "uint32"], [bytes(32), 1, 1, 1 << 26])
    try:
        g = int(raw(w3, "eth_estimateGas", [{"from": DEPLOYER, "to": HARNESS_AT, "data": "0x" + calldata.hex()}, "latest", {HARNESS_AT: {"code": hcode}}]), 16)
        out["gasVerifyOnly"] = g
        print(f"  verification gas on BSC (incl. 21k base tx): {g:,}")
    except Exception as exc:
        print(f"  eth_estimateGas with overrides unsupported here: {exc}")

    print("4. ProofMining.submit() executed by the BSC client (state override)")
    art = json.loads((ROOT / "contracts/out/ProofMining.sol/ProofMining.json").read_text())
    cfg = {**DEFAULT_IDENTITY, **PRESETS["mainnet-test"]}
    cfg.pop("startDelay")
    cfg["startTime"] = 0  # genesis = simulated creation block, so epoch 0 is current
    ctor = encode(["(uint64,uint64,uint32,uint256,uint64,uint256,uint64,uint64,string,string)"], [tuple(cfg[k] for k in FIELDS)])
    initcode = art["bytecode"]["object"] + ctor.hex()
    nonce = w3.eth.get_transaction_count(DEPLOYER)
    mining = to_checksum_address(keccak(rlp.encode([bytes.fromhex(DEPLOYER[2:]), nonce]))[12:])
    runtime = raw(w3, "eth_call", [{"from": DEPLOYER, "data": initcode}, "latest"])
    result("creation simulates", len(runtime) > 1000, f"runtime {len(runtime) // 2 - 1} bytes at would-be address {mining}")
    deploy_gas_launch = int(raw(w3, "eth_estimateGas", [{"from": DEPLOYER, "data": initcode}, "latest"]), 16)
    out["gasDeploy"] = deploy_gas_launch
    print(f"  deployment gas (estimate): {deploy_gas_launch:,}")

    challenge = keccak(b"readonly-simulation-challenge")
    ep0 = int(slot(0, base=0), 16)
    base_state = {word(5)[:2] + hex(5)[2:].rjust(64, "0"): word(1),           # started = true
                  hex(ep0): word(challenge), hex(ep0 + 1): word(1)}          # epoch 0 challenge, minDifficulty 1
    base_state = {("0x" + k[2:].rjust(64, "0")): v for k, v in base_state.items()}
    ov = lambda extra=None: {mining: {"code": runtime, "stateDiff": {**base_state, **(extra or {})}}}
    header = job_header(56, mining, 0, challenge, BENEFICIARY, 0, 16)
    jh = raw(w3, "eth_call", [{"to": mining, "data": "0x" + (keccak(b"jobHeader(uint256,address,uint16,uint256)")[:4]
             + encode(["uint256", "address", "uint16", "uint256"], [0, BENEFICIARY, 0, 16])).hex()}, "latest", ov()])
    result("job header", bytes.fromhex(jh[2:]) == header, "BSC node jobHeader == independent Python job_header (chain 56)")
    d = 16
    n = next(i for i in range(5000) if check(header, i, 0, 1 << 26, d)[0])
    submit = lambda e, nn, dd: "0x" + (keccak(b"submit(uint256,address,uint16,uint64,uint256)")[:4]
                                       + encode(["uint256", "address", "uint16", "uint64", "uint256"], [e, BENEFICIARY, 0, nn, dd])).hex()
    tx = {"from": DEPLOYER, "to": mining, "data": submit(0, n, d)}
    raw(w3, "eth_call", [tx, "latest", ov()])
    result("valid proof", True, f"CPU-found nonce {n} at difficulty {d} accepted by the BSC client")
    g_first = int(raw(w3, "eth_estimateGas", [tx, "latest", ov()]), 16)
    repeat = {slot(0, BENEFICIARY, base=1): word(5), hex(ep0 + 2): word(5), hex(ep0 + 3): word(1),
              "0x" + hex(6)[2:].rjust(64, "0"): word(keccak(b"e")), "0x" + hex(7)[2:].rjust(64, "0"): word(1)}
    repeat = {("0x" + k[2:].rjust(64, "0")): v for k, v in repeat.items()}
    g_repeat = int(raw(w3, "eth_estimateGas", [tx, "latest", ov(repeat)]), 16)
    out["gasSubmitFirst"], out["gasSubmitRepeat"] = g_first, g_repeat
    print(f"  submit gas: first proof of an account in an epoch {g_first:,}; repeat {g_repeat:,}")

    def expect_revert(name, txn, overrides, error):
        try:
            raw(w3, "eth_call", [txn, "latest", overrides])
            result(name, False, "did not revert")
        except RuntimeError as exc:
            data = json.dumps(exc.args[0])
            result(name, err_selector(error)[2:] in data, f"reverted with {error}" if err_selector(error)[2:] in data else data[:120])

    spent = {"0x" + slot(keccak(header + n.to_bytes(8, "big")), base=3)[2:].rjust(64, "0"): word(1)}
    expect_revert("duplicate proof", tx, ov(spent), "DuplicateSolution")
    expect_revert("insufficient work", {**tx, "data": submit(0, n, 1 << 128)}, ov(), "InsufficientWork")
    expect_revert("unopened epoch", {**tx, "data": submit(1, n, d)}, ov(), "EpochNotOpen")
    open_ov = {mining: {"code": runtime}}
    g_open = int(raw(w3, "eth_estimateGas", [{"from": DEPLOYER, "to": mining, "data": "0x" + keccak(b"openEpoch()")[:4].hex()}, "latest", open_ov]), 16)
    out["gasOpenEpochFirst"] = g_open
    print(f"  openEpoch (first opening) gas: {g_open:,}")

    print("5. costs at the current gas price")
    def cost(gas):
        bnb = gas * gas_price / 1e18
        return {"gas": gas, "bnb": bnb, "usd": round(bnb * price, 4) if price else None}
    out["costs"] = {"deploy (one ProofMining + ProofToken)": cost(deploy_gas_launch),
                    "submit, first proof in epoch": cost(g_first), "submit, repeat": cost(g_repeat),
                    "openEpoch": cost(g_open), "claimMany (local measurement, 1-2 epochs)": cost(136_000)}
    for k, v in out["costs"].items():
        print(f"  {k:<42} {v['gas']:>10,} gas  {v['bnb']:.8f} BNB  ${v['usd']}")
    out["ok"] = ok
    args.out.write_text(json.dumps(out, indent=2) + "\n")
    print(f"RESULT: {'ALL READ-ONLY CHECKS PASSED' if ok else 'FAILURES - see above'} -> {args.out}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
