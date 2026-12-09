# ProofMint Protocol v1 — Mining Specification

Status: prototype (devnet). Parameters marked *placeholder* are not tokenomics decisions.

## 1. Proof-of-work function

ProofMint uses **Autolykos v2** (Ergo) without modification:

```
hit(msg, nonce, h, N):
  i     = BE64(last 8 bytes of H(msg || nonce)) mod N
  f     = element(i)                                   # 31 bytes
  J     = [BE32(E[t..t+4]) mod N for t in 0..31],  E = H(f || msg || nonce) || first 3 bytes of it
  hit   = H(BE256(sum(element(j) for j in J)))         # read as a big-endian uint256

element(j) = last 31 bytes of H(BE32(j) || BE32(h) || M)
M          = BE64(0) || BE64(1) || ... || BE64(1023)   # 8192 bytes
H          = BLAKE2b-256
```

- `msg` (32 bytes): the ProofMint job header (section 2).
- `nonce`: 8 bytes, chosen by the miner, hashed big-endian.
- `h`: the epoch number, 4 bytes big-endian. A new epoch means a new table.
- `N`: table size (`tableSize`), fixed at deployment. Devnet and testnet use 2^26 elements
  (a 2 GiB table), which fits 4 GB+ GPUs.

Mining is memory-bound. A miner precomputes all `N` elements (2^26 × 65 BLAKE2b compressions,
about 3.4 s on a GTX 1660 SUPER). After that, each nonce costs 3 compressions plus 33 random
32-byte table reads. A verifier needs no table: it recomputes the 33 elements it needs.

The implementations are bit-exact with each other and with Ergo's official test vector
(height 614400, N = 70,464,240, nonce 0x3105 → hit `0002fcb1…412a`):

| Implementation | Location | Checked against Ergo vector |
|---|---|---|
| Python reference | `reference/autolykos2.py` | yes (`pytest reference`) |
| Solidity verifier (BLAKE2b precompile 0x09) | `contracts/src/lib/Autolykos2.sol` | yes (`forge test`) |
| OpenCL GPU kernel | `miner/proofminer/kernels/autolykos2.cl` | yes (`proofminer selftest --ergo`) |

## 2. Job header

```
msg = keccak256(abi.encode(
        keccak256("ProofMint.v2.job"), chainId, miningContract,
        epoch, challenge[epoch], beneficiary, tipBps, difficulty))
```

The header binds the chain id and contract, so a proof can't be replayed on another chain or
deployment. It binds the epoch challenge, so no work can be done before the epoch opens. It binds
the beneficiary and tip, so a proof can't be redirected. It binds the difficulty, so the difficulty
is chosen before hashing and a solution is valid for exactly that difficulty. Anyone can submit a
proof, but it always credits the beneficiary it was mined for, with the work it was mined for.

Job format v1 (`keccak256("ProofMint.v1.job")`, no difficulty) was used by the retired deployments.
It let a miner declare the difficulty after seeing the hit, and let anyone copy a pending proof and
resubmit it at the minimum difficulty (AUDIT_REPORT_2026-12-09, C-1 and C-2). Do not use it.

## 3. Validity and work credit

A submission `(epoch, beneficiary, tipBps, nonce, d)` is accepted iff all of these hold:

0. Mining has started (`block.timestamp ≥ genesis`) and `epoch ≤ 2^31 − 1`.
1. Epoch `epoch` was opened (it has a non-zero challenge).
2. `block.timestamp < epochEnd(epoch) + submissionGrace`.
3. `minDifficulty[epoch] <= d <= 2^128`, and `tipBps <= 10000`.
4. `keccak256(msg || nonce)` has not been used before (`msg` includes `d`, so this key is per difficulty).
5. `hit(msg, nonce, epoch, N) < (2^256 - 1) / d`.

An accepted proof credits `d` units of work. `d * tipBps / 10000` goes to `msg.sender` (the
relayer or pool that paid gas) and the rest to `beneficiary`. Each accepted proof gets a sequential
`proofId` and emits `ProofInscribed`. That event holds everything needed to re-verify the proof
from scratch.

**Self-chosen difficulty.** The miner picks `d` before hashing, because `d` is part of `msg`. A hash
of that job meets difficulty `d` with probability `1/d` and earns `d` work, so the expected credit per
hash is 1 whatever `d` is. Large miners pick a high `d` and submit rarely; small miners pick a low `d`
and submit often enough to keep variance low. The epoch's `minDifficulty` exists only to cap how many
submissions the chain processes. (This only holds because `d` is committed in the header: with v1
headers a miner could pick the largest `d` a found hit allows, earning about `1 + ln(2^128 / dmin)` per
hash instead of 1.)

## 4. Epochs, challenge, difficulty floor

- `genesis = startTime` (a deployment parameter; 0 means "at deployment"). Before it, `openEpoch`,
  `submit` and `currentEpoch` revert with `NotStarted`. This allows a fair launch: the contract
  address, source code and start time can be published before anyone can mine.
- `epoch = (block.timestamp - genesis) / epochLength`. Epochs use timestamps, not block numbers,
  because BSC block times have changed several times through hard forks.
- An epoch is opened by the first state-changing call in it (`submit` or `openEpoch`):

  ```
  challenge[e] = keccak256(abi.encode(previousChallenge, entropy, e, blockhash(block.number - 1)))
  ```

  - `previousChallenge` is the last opened epoch's challenge. For the very first epoch it is
    `keccak256(abi.encode(JOB_TAG, chainId, miningContract))`.
  - `entropy` is a hash chain over every accepted proof:
    `entropy = keccak256(abi.encode(entropy, keccak256(header ‖ nonce), hit))`.
  - The parent block hash means nobody can compute the challenge before the opening block is built
    (finding F-1).
  - `EpochOpened(epoch, challenge, minDifficulty, entropy, parentBlockHash, hashrate, reward)` logs
    every input, so anyone can re-derive the challenge and the epoch's reward tier.
- An epoch that was never opened (no activity, or before a late first opening) cannot be mined, and
  its emission is never minted.
- Domain bounds (Autolykos v2 uses 31-bit values): `2^16 ≤ tableSize ≤ 2^31 − 1`, `epoch ≤ 2^31 − 1`.
- `minDifficulty[e] = clamp(minDifficulty[last] * submissions[last] / targetSubmissions, ×½, ×2)`,
  halved once per idle epoch, never below `minDifficultyFloor`.
- Reorgs: BSC has fast finality (a few seconds). Miners should read jobs with the `finalized`
  block tag on mainnet (`--block-tag finalized`). Then a challenge they mine against cannot be
  reorganized away.

## 5. Emission and claims

- **Participation tiers.** An epoch's reward is fixed when the epoch opens:
  - `hashrate = totalWork[e − 1] / epochLength` if `e − 1` was the last opened epoch, otherwise 0. This is the
    previous epoch's verified work per second, counted up to the opening transaction.
  - `base(e) = initialEpochReward >> (e / halvingInterval)`.
  - `reward(e)` = the reward of the highest tier `i` with `hashrate ≥ tierHashrate[i]`, halved the same way, or
    `base(e)` below the first tier.
  - The reward is trimmed to `maxSupply − emissionAssigned`. It is then stored in `epochState(e).reward`,
    added to `emissionAssigned`, and logged in `EpochOpened(…, hashrate, reward)`.
- `emissionAssigned ≤ maxSupply` always holds, so the token cap (`maxSupply`) can never block a claim. Once
  the cap is reached, epochs still open but pay nothing: mining ends. A zero-work epoch's reward is never
  minted.
- Launch values: base 500 PROOF per hourly epoch; 2,000 PROOF from 4.5 GH/s; 20,000 PROOF from 45 GH/s; no
  halving (`halvingInterval = 2^64 − 1`); `maxSupply = 21,000,000 PROOF`.
- Deployments without tiers (`tierHashrate = []`, `maxSupply = 0`) behave as before: `reward(e) = base(e)`,
  and the cap is `2 × initialEpochReward × halvingInterval`.
- After `epochEnd(e) + submissionGrace`, anyone can call `claim(e, account)`. The account's share is
  `share = reward(e) × workOf[e][account] / totalWork[e]`, rounded down. Dust is never minted.
- **Mining fee.** `fee = share × feeBps / 10000`, rounded down, is minted to the immutable `feeRecipient`
  (event `MiningFee(epoch, account, recipient, fee)`). The miner receives `share − fee` (event
  `Claimed(epoch, account, share − fee)`), minted to the account, or to MiningLots and credited when lots
  are enabled. `feeBps` is fixed at deployment and can be at most 1,000 (10%). The launch uses 200 (2%) to
  the treasury wallet. The fee does not change emission: fee plus miner amounts equal the epoch reward.

## 6. Independent audit

`python -m reference.audit --rpc … --contract … --deployment deployments/<chainId>.json [--js]`
rebuilds the protocol state from raw events and block headers and checks it against the chain:

- configuration against the deployment record;
- every challenge, entropy step and difficulty retarget;
- every proof's header, hit, difficulty range, submission window and uniqueness;
- per-account and per-epoch work against storage;
- every claim's timing and amount, and that each mint matches a claim and supply stays within the cap.

`--js` recomputes every hit with the independent JavaScript implementation as well. The auditor is
mutation-tested in `tests/test_integration_audit.py`. Implementations of the hit function are
cross-checked on `vectors/autolykos2.json` (see `docs/SECURITY_REVIEW.md` §4).
