# Gas per user action (Foundry gas report)

Measured with `forge test --gas-report` on the unit and integration suites (local EVM). On BSC mainnet the
real client measured within ±1% for `submit` and deployment (see MAINNET_TEST.md).

Costs at 0.05 gwei and BNB = $450:
- `submit` (~1.04–1.12M gas) ≈ $0.024–0.025;
- `claim` (~151k) ≈ $0.0034;
- issuing one lot (~72k incremental) ≈ $0.0016;
- `redeem` (~85–94k) ≈ $0.002;
- marketplace actions (100–255k) ≈ $0.002–0.006.

`issueLots` scales linearly with the number of lots: 100 lots ≈ 7.2M gas, well within a block. The miner
CLI issues at most 50 lots per call by default.

| Contract | Function | Min | Avg | Median | Max | Calls |
|---|---|---|---|---|---|---|
| LotMarket | buyListing | 33563 | 56896 | 33814 | 126395 | 4 |
| LotMarket | cancelBid | 48074 | 48074 | 48074 | 48074 | 1 |
| LotMarket | cancelListing | 33193 | 47170 | 54133 | 54184 | 3 |
| LotMarket | list | 139438 | 140161 | 139483 | 142240 | 4 |
| LotMarket | placeBid | 132503 | 137236 | 137279 | 137327 | 258 |
| LotMarket | sellToBid | 30099 | 162321 | 154654 | 254366 | 168 |
| MiningLots | issueLots | 23872 | 1506410 | 817264 | 7191271 | 275 |
| MiningLots | redeem | 23747 | 61949 | 84517 | 94117 | 7 |
| MiningLots | redeemMany | 134065 | 134065 | 134065 | 134065 | 1 |
| MiningLots | transferFrom | 59883 | 59883 | 59883 | 59883 | 1 |
| MiningLots | withdraw | 21977 | 88628 | 89473 | 97021 | 247 |
| PoolPayout | claim | 27607 | 72287 | 75451 | 114824 | 6 |
| PoolPayout | publish | 22868 | 88466 | 80195 | 170607 | 4 |
| PoolPayout | pullFromLots | 105362 | 105362 | 105362 | 105362 | 1 |
| ProofMarket | buy | 36116 | 87259 | 103111 | 103863 | 263 |
| ProofMarket | cancel | 30901 | 53198 | 60095 | 68598 | 3 |
| ProofMarket | placeBuy | 225734 | 225764 | 225764 | 225794 | 2 |
| ProofMarket | placeSell | 29566 | 222657 | 225475 | 225535 | 269 |
| ProofMarket | sell | 40520 | 78412 | 83681 | 105769 | 4 |
| ProofMining | claim | 22381 | 148517 | 151182 | 151182 | 285 |
| ProofMining | openEpoch | 89419 | 100355 | 99872 | 106551 | 42 |
| ProofMining | submit | 29257 | 1044676 | 1038135 | 1123659 | 3656 |
| Treasury | assign | 22175 | 50275 | 52222 | 74482 | 4 |
| Treasury | execute | 30974 | 42546 | 31042 | 77127 | 4 |
| Treasury | propose | 25763 | 118285 | 162063 | 167031 | 3 |

