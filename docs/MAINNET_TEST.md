# ProofMint — BNB Smart Chain Mainnet Test Run (Step 2)

**Date:** 2026-12-08. **Chain:** BNB Smart Chain mainnet (chain id 56).

**What this is:** a bounded end-to-end test using a deliberately worthless, clearly labelled test token
(**"ProofMint Test" / tPROOF**, total cap **2 tPROOF**, 1 tPROOF in epoch 0, halving every epoch). It is
**not the $PROOF launch**. There was no liquidity, sale or marketplace.

**Testnet:** skipped at the owner's direction in favour of this bounded mainnet test (see MAINNET_READINESS.md).

## Result: PASSED (after three tooling bugs found on mainnet were fixed and re-tested)

| Requirement | Result |
|---|---|
| Deployed code equals the committed build | ✅ `contracts/src` identical to `17ad75d`; on-chain runtime bytecode of all 4 contracts equals the local build (immutables masked) |
| Real GPU proofs for two independent addresses | ✅ 30 mined proofs (A and B) + 1 withheld replay-test proof, all accepted |
| Multiple difficulties | ✅ ≈3.53×10⁹ (4 per epoch target), ≈1.18×10⁹ (12 per epoch target), 6.7×10⁷ (floor, replay proof) |
| Epoch transitions | ✅ 13 epochs opened (0–12); proofs in epochs 1, 8, 9, 10, 11, 12 |
| Duplicate submission | ✅ rejected on mainnet with `DuplicateSolution` (34,617 gas) |
| Cross-deployment replay | ✅ same proof sent to the identically configured deployment B: rejected on mainnet with `InsufficientWork` |
| Cross-chain replay | ✅ on two local forks of the same mainnet state: accepted with chain id 56, rejected with chain id 31337 (`InsufficientWork`) |
| Reward calculations | ✅ all 9 epoch claims equal `floor(reward × work / totalWork)`, computed independently |
| Token balances | ✅ A = 0.505737342534041941, B = 0.001831016840958056 tPROOF; each equals the sum of its computed rewards; supply = sum of claims |
| Independent audit of public mainnet data | ✅ 418 checks; every challenge, entropy step, retarget, proof (hit recomputed in Python **and** JavaScript), window, claim and mint re-derived; completeness proven against on-chain counters |
| Every address and transaction hash recorded | ✅ below (52 transactions; wallet nonce 52) |
| Gas compared with the local chain | ✅ below |
| Spend | **0.00206373175 BNB (≈ $0.93 at $450/BNB)**; balance change equals the sum of receipt fees to the wei; cap was 0.01 BNB |

## Addresses

| Role | Address |
|---|---|
| ProofMining A (primary) | [`0xe3D5f4B84df086eC0f8ebd9252AD7Bb6f71A1DD0`](https://bscscan.com/address/0xe3D5f4B84df086eC0f8ebd9252AD7Bb6f71A1DD0) |
| ProofToken A (tPROOF) | [`0xB9a0d043Fe65Ae2a2801710cE39105C65cFeC015`](https://bscscan.com/address/0xB9a0d043Fe65Ae2a2801710cE39105C65cFeC015) |
| ProofMining B (replay target only) | [`0x43b610C1919Bc69D81ab87850545D0de22ee4450`](https://bscscan.com/address/0x43b610C1919Bc69D81ab87850545D0de22ee4450) |
| ProofToken B | [`0x7DCd88B7822E18DE4B0E02a8030a8bA62337FF3c`](https://bscscan.com/address/0x7DCd88B7822E18DE4B0E02a8030a8bA62337FF3c) |
| Deployer / gas payer | `0x23092ad06aFA77eb3e49fBfF9eFc15e364FF7bb6` |
| Beneficiary A | `0xdadc20E249c8b0FA909e92f2D1bb450bf1171CFd` |
| Beneficiary B | `0xe7a8D2441bD3EECD58002907623528bE4a58AD9a` |

Configuration (both deployments): epoch 300 s, grace 90 s, N = 2^26, initial reward 1 tPROOF, halving every
epoch, difficulty floor 2^26, target 50 submissions, start time 1796723683 (shared by A and B).

## Failures found on mainnet, and their fixes

Each one stopped the run. None was in the contracts. Each fix was committed, then the step was re-run.

| # | Failure | Root cause | Fix (commit) |
|---|---|---|---|
| 1 | Replay step crashed: `missing trie node` | Public BSC seed nodes fail `eth_call` with the literal `finalized` tag (0/6) but serve the same block by number (6/6). 1rpc's `finalized` lags ~720 blocks. | Resolve `finalized` to a number and retry 2 and 4 blocks earlier (`0d0562d`) |
| 2 | First mining run: **0 proofs in ~24 min**, GPU at 19 W | Synchronous job refresh took **22–31 s** over public RPC and ran every 3 s, so the GPU mostly idled. Local chains hid this. | Background `JobWatcher` with one read block per refresh and locally computed headers (`03e5f36`). Rerun: 30/30 accepted at a sustained 47.1 MH/s. |
| 3 | Verification and audit could not read the event history | Public endpoints rate-limit (429, −32005), cap windows at 25 blocks, serve "only the latest 250 blocks" on some backends, or reject `eth_getLogs`. | Adaptive multi-endpoint log fetching, plus a **receipt-based audit**: events come from all 52 recorded receipts, and completeness is proven against `proofCount`, every epoch's challenge and submission count, and total supply. |

Earlier, on the local mainnet fork, the precompile's account could not be loaded from a pruned upstream
node. Fixed with `warm_fork()` (see MAINNET_READINESS.md §9).

## Mining performance on mainnet (GTX 1660 SUPER, OpenCL prototype kernel)

Sustained 46.8–47.2 MH/s at 94–105 W, peak 76 °C, VRAM 2.85 of 6 GiB. Table build ~3.4 s per epoch.
Session results: phase 1 found and accepted 5/5; phase 2 found and accepted 25/25; 0 rejected, 0 stale.

## Gas: mainnet compared with the local chain

| Transaction | Mainnet (min – max, n) | Local chain | Note |
|---|---|---|---|
| deploy (ProofMining + ProofToken) | 2,925,546 (n=2) | 2,913,259 – 2,925,546 | identical bytecode; difference is constructor args |
| submit, first proof of an account in an epoch | 1,055,333 – 1,123,697 (n=9) | 1,089,533 – 1,123,733 | |
| submit, repeat | 1,038,221 – 1,093,877 (n=22) | 1,038,233 – 1,055,345 | the max includes a submit that also opened its epoch (`_sync`) |
| openEpoch (standalone) | 89,424 – 99,872 | 99,872 – 106,524 | 1,093,877 is reported when the opening happened inside a submit |
| claimMany | 185,301 (4 epochs) – 235,855 (5 epochs) | 118,417 – 135,517 (1–2 epochs) | ≈ 45k gas per additional epoch |
| duplicate (rejected) | 34,617 | ~26k–30k | rejected before verification |
| cross-deployment replay (rejected) | ≈ 1.0M | — | full verification runs, then `InsufficientWork` |

At 0.05 gwei and $450/BNB a submission costs ≈ $0.024–0.025, and the whole test cost $0.93.

## Reproduce / re-verify

```powershell
python tools/testnet_e2e.py --network mainnet verify
python -m reference.audit --rpc https://bsc-dataseed.bnbchain.org --contract 0xe3D5f4B84df086eC0f8ebd9252AD7Bb6f71A1DD0 `
       --deployment deployments/56.json --tx-files deployments/56-tx.jsonl,deployments/56-proofs.jsonl --js
```

Raw records: `deployments/56.json`, `56-replay-target.json`, `56-tx.jsonl`, `56-proofs.jsonl`, `56-run.log`,
`56-results.json`, `56-readonly.json`.

## Every transaction (52)

| # | Block | Kind | Status | Gas | Detail | Tx hash |
|---|---|---|---|---|---|---|
| 1 | 138125972 | deploy-A | ✅ | 2,925,546 | ProofMining 0xe3D5f4B84df086eC0f8ebd9252AD7Bb6f71A1DD0 | [`0xa102b3a9…9ccb34`](https://bscscan.com/tx/0xa102b3a91fe64c94c1b52f521a250e9d622b993e6db2dfb1b5f815739e9ccb34) |
| 2 | 138125998 | deploy-B | ✅ | 2,925,546 | ProofMining 0x43b610C1919Bc69D81ab87850545D0de22ee4450 | [`0x9fabea90…ab75c6`](https://bscscan.com/tx/0x9fabea9071d65c0c6b8e729fdf7a5190785039098df38fef838f9dd71cab75c6) |
| 3 | 138126340 | openEpoch-A | ✅ | 99,872 | epoch 0 | [`0xee791e41…6b1847`](https://bscscan.com/tx/0xee791e4132bbaedc94d12632b0e170e7491182a1f00330bd412fd850056b1847) |
| 4 | 138126351 | openEpoch-B | ✅ | 99,872 | epoch 0 | [`0x98034c42…fdd632`](https://bscscan.com/tx/0x98034c42cd9a0eb500a6b9cc023bb24700648d82274560aa3e79c67b5cfdd632) |
| 5 | 138127156 | openEpoch-A | ✅ | 106,524 | epoch 1 | [`0xd349615b…8d9328`](https://bscscan.com/tx/0xd349615be94f6eb991dd536970e13105357c8bc43fb5ff9119b14eaebe8d9328) |
| 6 | 138127171 | openEpoch-B | ✅ | 106,524 | epoch 1 | [`0x22c4d817…0ff8bc`](https://bscscan.com/tx/0x22c4d817bb17b706ec66f373f6f945d1f8b9341715c8f569aeec71ae170ff8bc) |
| 7 | 138127283 | replay-to-B | ❌ revert (expected) | 1,008,699 | cross-deployment replay (expected revert InsufficientWork) | [`0x1ce0ce48…89fa7f`](https://bscscan.com/tx/0x1ce0ce4898a74e6e6f435e32904f64085193c8e79a61e9e592229f95ac89fa7f) |
| 8 | 138127289 | submit-withheld-A | ✅ | 1,123,697 | withheld GPU proof, epoch 1 | [`0x52476ee2…0db708`](https://bscscan.com/tx/0x52476ee291963386b11242f802438ed3b9f6e77e5651134f80d9c003610db708) |
| 9 | 138127301 | duplicate-to-A | ❌ revert (expected) | 34,617 | duplicate proof (expected revert DuplicateSolution) | [`0x6bf946c6…b724ee`](https://bscscan.com/tx/0x6bf946c6d05b0cda3c629c76b9dbbdb7660e60be0b415fd156b5c7d3ebb724ee) |
| 10 | 138127625 | openEpoch | ✅ | 89,424 | epoch 2 | [`0x689864c5…34d613`](https://bscscan.com/tx/0x689864c5fc33c89e181f45c5625c1b4522d44bb855d914342d4cd0307434d613) |
| 11 | 138128322 | openEpoch | ✅ | 89,424 | epoch 3 | [`0x6dd96693…7a44dc`](https://bscscan.com/tx/0x6dd966934615935f3510b1fa251311dd1af1569b5c5ef7442f2b561de97a44dc) |
| 12 | 138128980 | openEpoch | ✅ | 89,424 | epoch 4 | [`0x071940be…e36b87`](https://bscscan.com/tx/0x071940bef96c972c2bab25d8ab689b36c26e9d8e69519663872b749d81e36b87) |
| 13 | 138129687 | openEpoch | ✅ | 89,424 | epoch 5 | [`0x106f7ce1…bd629f`](https://bscscan.com/tx/0x106f7ce19accb2dc7c59b5f342b905696a4e69bc262dd2df791987fbd6bd629f) |
| 14 | 138130335 | openEpoch | ✅ | 89,424 | epoch 6 | [`0x317f7597…6eeb3b`](https://bscscan.com/tx/0x317f759778071baddd44fe24f686bcfac77217a926eb631a5483e7d9786eeb3b) |
| 15 | 138131499 | openEpoch | ✅ | 89,424 | epoch 7 | [`0xa65f60e1…a3fa3e`](https://bscscan.com/tx/0xa65f60e18909c95f987955518792af337cafe4060912a9683d6d7610c6a3fa3e) |
| 16 | 138131640 | openEpoch | ✅ | 89,424 | epoch 8 | [`0xc1b0e1fd…ab82b2`](https://bscscan.com/tx/0xc1b0e1fdded76320950419d8479336ae5f19cb780192825ab3c0628505ab82b2) |
| 17 | 138131869 | submit | ✅ | 1,089,545 | epoch 8, d=3,529,479,696, → 0xdadc20… | [`0xd8d6029f…bd2d7f`](https://bscscan.com/tx/0xd8d6029f0e0ea00a20c6fdcada1da1d9146972bd73bedc6bd7e86bb2debd2d7f) |
| 18 | 138132127 | submit | ✅ | 1,038,233 | epoch 8, d=3,527,338,322, → 0xdadc20… | [`0x93015ae8…cf3dc4`](https://bscscan.com/tx/0x93015ae8b369dec9ba304c80ca73d0b0346e14ed90fc896a2da69532abcf3dc4) |
| 19 | 138132299 | submit | ✅ | 1,093,877 | epoch 8, d=3,534,707,031, → 0xdadc20… | [`0x78ccd3f2…54aa85`](https://bscscan.com/tx/0x78ccd3f21044c661b1ebfd9d599d1b6a679306280a8d2fb684277b8fd854aa85) |
| 20 | 138132305 | openEpoch | ✅ | 25,778 | epoch 9 | [`0xf34952e7…8e1cd8`](https://bscscan.com/tx/0xf34952e7d80443473996fba4957d25130103e587f147dd7ca54bbecd638e1cd8) |
| 21 | 138132465 | submit | ✅ | 1,089,533 | epoch 9, d=3,532,184,250, → 0xe7a8D2… | [`0x6f178b71…71d219`](https://bscscan.com/tx/0x6f178b718c671993cf8127e79a66e952cabe94c323c643c7dced7b965671d219) |
| 22 | 138132657 | submit | ✅ | 1,055,345 | epoch 9, d=3,530,900,355, → 0xdadc20… | [`0xcefe8b81…33347a`](https://bscscan.com/tx/0xcefe8b8122dc3e64b8e6a72e6e199e536edca0d4573eed08307709e41c33347a) |
| 23 | 138132960 | openEpoch | ✅ | 89,424 | epoch 10 | [`0x8ffc7086…7753ba`](https://bscscan.com/tx/0x8ffc7086c9b287c3fb304e046678574433dc64dfe6b7121f6d611d6ce17753ba) |
| 24 | 138133217 | submit | ✅ | 1,089,545 | epoch 10, d=1,177,241,035, → 0xdadc20… | [`0xd8da88f2…76b0ea`](https://bscscan.com/tx/0xd8da88f27b8cc63847d449de28bc0b00330c37e915703a96e976450bf976b0ea) |
| 25 | 138133241 | submit | ✅ | 1,038,245 | epoch 10, d=1,178,588,819, → 0xdadc20… | [`0x3abbc618…bf7ee8`](https://bscscan.com/tx/0x3abbc6181711c8637eb0b0b1c8b40c1abff2ae0e56ae3da0ab3265857cbf7ee8) |
| 26 | 138133306 | submit | ✅ | 1,055,333 | epoch 10, d=1,177,254,959, → 0xe7a8D2… | [`0x12a4847f…0eb410`](https://bscscan.com/tx/0x12a4847fd8c92a4fa274effce4fd93aaf3d99d78847ee59a867efc73300eb410) |
| 27 | 138133399 | submit | ✅ | 1,038,245 | epoch 10, d=1,178,287,334, → 0xdadc20… | [`0x04c30c73…05b238`](https://bscscan.com/tx/0x04c30c73cd0d7ba86a9eb51ba7faea1ebae089f55ba0fe1e57da3ceea705b238) |
| 28 | 138133538 | submit | ✅ | 1,038,245 | epoch 10, d=1,176,287,885, → 0xdadc20… | [`0xc594ff62…a47f78`](https://bscscan.com/tx/0xc594ff62701bf7ee0eec81a08c077914df8b13bf2cf151385b65ee0897a47f78) |
| 29 | 138133547 | submit | ✅ | 1,038,233 | epoch 10, d=1,176,243,301, → 0xe7a8D2… | [`0x4e115158…0749c6`](https://bscscan.com/tx/0x4e1151580f5bcb6233615e909f46c2939b939098feb8adb277c48871c10749c6) |
| 30 | 138133559 | submit | ✅ | 1,038,233 | epoch 10, d=1,175,128,339, → 0xe7a8D2… | [`0x86421abf…31c052`](https://bscscan.com/tx/0x86421abfcd676c9e7e5840840971d3119d68d76e146d64e44690875ae631c052) |
| 31 | 138133638 | openEpoch | ✅ | 89,424 | epoch 11 | [`0x8813149f…caa3f0`](https://bscscan.com/tx/0x8813149ff9edcb6e52f395253cfb5b12e07acffb538edd00e0618611f3caa3f0) |
| 32 | 138133649 | submit | ✅ | 1,038,245 | epoch 10, d=1,176,608,097, → 0xdadc20… | [`0x6e599ba6…744cf8`](https://bscscan.com/tx/0x6e599ba676816697cc3df266186164ed83b33d4f066151e874c2eb92f3744cf8) |
| 33 | 138133721 | submit | ✅ | 1,089,533 | epoch 11, d=1,175,749,148, → 0xe7a8D2… | [`0xe1b715e3…adfea6`](https://bscscan.com/tx/0xe1b715e3f07397b4c585698f36bf0b54f582b03780186c6d9f03cbec8cadfea6) |
| 34 | 138133738 | submit | ✅ | 1,038,233 | epoch 11, d=1,177,347,133, → 0xe7a8D2… | [`0x366d7a6f…770862`](https://bscscan.com/tx/0x366d7a6fb89e02e5cc164622918a54614c4a45c5c44f33fc351b9ed931770862) |
| 35 | 138133746 | submit | ✅ | 1,038,233 | epoch 11, d=1,176,082,697, → 0xe7a8D2… | [`0xd034f2fa…954c64`](https://bscscan.com/tx/0xd034f2fade9ae8c8c3284264d2e22622f1d3127b9b4862d20196d15f6a954c64) |
| 36 | 138133754 | submit | ✅ | 1,055,345 | epoch 11, d=1,172,951,438, → 0xdadc20… | [`0xcc91e8ac…0efda0`](https://bscscan.com/tx/0xcc91e8ac8599633be17ce63c55173edad648d40fc09f1ca3a1fd462ef10efda0) |
| 37 | 138133846 | submit | ✅ | 1,038,233 | epoch 11, d=1,175,373,255, → 0xe7a8D2… | [`0x72dccd16…a48497`](https://bscscan.com/tx/0x72dccd16dbc7ec3614058f20f39e2556340bd1d03dc0475256fed05b28a48497) |
| 38 | 138133949 | submit | ✅ | 1,038,233 | epoch 11, d=1,178,839,319, → 0xe7a8D2… | [`0x9022fd18…f5ea60`](https://bscscan.com/tx/0x9022fd1803b9f85ae237a0788a4dade63691470842e75fedaa8bc97220f5ea60) |
| 39 | 138133992 | submit | ✅ | 1,038,233 | epoch 11, d=1,176,238,163, → 0xe7a8D2… | [`0x96f5660c…9b74ac`](https://bscscan.com/tx/0x96f5660c9e607da1fb0ff3b89308812d02b2474822c28e0f259cff7c989b74ac) |
| 40 | 138134037 | submit | ✅ | 1,038,245 | epoch 11, d=1,178,763,253, → 0xdadc20… | [`0xec11e458…17042a`](https://bscscan.com/tx/0xec11e45833a40ce47589abee02c7516792879e3f6b5124ff6430adb47217042a) |
| 41 | 138134299 | submit | ✅ | 1,093,877 | epoch 11, d=1,177,277,192, → 0xdadc20… | [`0x41d7b319…989bef`](https://bscscan.com/tx/0x41d7b319de1dea1ccb5030cc5dfafd33c8f1c02affada5c86b0f81c463989bef) |
| 42 | 138134306 | openEpoch | ✅ | 25,778 | epoch 12 | [`0x9b219172…3f7aa5`](https://bscscan.com/tx/0x9b2191726da0fec4afc50f062a287486f5886eab075720ec90c9a5b6aa3f7aa5) |
| 43 | 138134311 | submit | ✅ | 1,038,245 | epoch 11, d=1,176,387,912, → 0xdadc20… | [`0x49b05f7a…5a0fb7`](https://bscscan.com/tx/0x49b05f7a1597f5162c91a05765cb1c7e0927f463df644117211cf4c3975a0fb7) |
| 44 | 138134322 | submit | ✅ | 1,038,245 | epoch 11, d=1,176,075,594, → 0xdadc20… | [`0x3d62b71b…d25377`](https://bscscan.com/tx/0x3d62b71b2d35051ede17333bdc271ad0b2098aed62351c453140ec7d69d25377) |
| 45 | 138134329 | submit | ✅ | 1,038,245 | epoch 11, d=1,177,203,396, → 0xdadc20… | [`0x6b9256ad…cbca67`](https://bscscan.com/tx/0x6b9256ad040c61127801be0eec8a6cf9e82f458b87ad5c7343c557de26cbca67) |
| 46 | 138134376 | submit | ✅ | 1,089,533 | epoch 12, d=1,176,419,664, → 0xe7a8D2… | [`0x4e70b877…ffccc2`](https://bscscan.com/tx/0x4e70b877611eaaafa80410539145f942050a7e0c3f8ce13b4e0031ce30ffccc2) |
| 47 | 138134388 | submit | ✅ | 1,038,233 | epoch 12, d=1,178,723,760, → 0xe7a8D2… | [`0x656b0503…55ac2d`](https://bscscan.com/tx/0x656b0503b7884d84c7e5252599810d3e10b2fb539b06fa7a06b785c21655ac2d) |
| 48 | 138134406 | submit | ✅ | 1,038,221 | epoch 12, d=1,176,604,885, → 0xe7a8D2… | [`0x7ba7d024…4e0ec4`](https://bscscan.com/tx/0x7ba7d024e8fadc5b7376d9509bee85e88a4139cb7ec184dd61dee201f24e0ec4) |
| 49 | 138134548 | submit | ✅ | 1,038,233 | epoch 12, d=1,175,956,485, → 0xe7a8D2… | [`0x2b0b74f7…357c45`](https://bscscan.com/tx/0x2b0b74f7a9d6be04023565d1e2f5349fab62abcbcc72d1f4dec129a110357c45) |
| 50 | 138134631 | submit | ✅ | 1,038,233 | epoch 12, d=1,179,157,318, → 0xe7a8D2… | [`0x770c97b7…76da5a`](https://bscscan.com/tx/0x770c97b7cd4e3339cba597cc66367571a4341f22ff39a3442b4436c71d76da5a) |
| 51 | 138135361 | claim | ✅ | 235,855 | 0xdadc20… epochs [1, 8, 9, 10, 11], +0.505737342534041941 tPROOF | [`0x97a62c84…62f8fa`](https://bscscan.com/tx/0x97a62c84a706fee85b9f5a25ee462a374d99d2ca6fe73f11010657e13762f8fa) |
| 52 | 138135542 | claim | ✅ | 185,301 | 0xe7a8D2… epochs [9, 10, 11, 12], +0.001831016840958056 tPROOF | [`0x2aac0518…bfcca5`](https://bscscan.com/tx/0x2aac0518518038e38fb5f4b70cabf86c1036ecf20ea90ed73e63a1cc2dbfcca5) |
