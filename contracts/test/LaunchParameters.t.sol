// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {ProofMining} from "../src/ProofMining.sol";
import {ProofToken} from "../src/ProofToken.sol";
import {MiningLots} from "../src/MiningLots.sol";

/// Verifies the documented $PROOF parameters (README "Planned launch parameters", tools/deploy.py preset
/// `mainnet-launch`) against the actual contracts. Lot size is a documentation/testing placeholder.
contract LaunchParametersTest is Test {
    ProofMining internal mining;
    ProofToken internal token;
    MiningLots internal lots;

    uint256 internal constant R = 300 ether;
    uint256 internal constant H = 35_000;
    address internal constant TREASURY = 0x23092ad06aFA77eb3e49fBfF9eFc15e364FF7bb6; // treasury wallet

    function setUp() public {
        vm.warp(1_800_000_000);
        mining = new ProofMining(
            ProofMining.Config({
                epochLength: 3600, submissionGrace: 600, tableSize: 1 << 26, initialEpochReward: R,
                halvingInterval: uint64(H), minDifficultyFloor: 1 << 28, targetSubmissions: 200,
                startTime: uint64(block.timestamp + 48 hours), tokenName: "ProofMint", tokenSymbol: "PROOF",
                lotSize: 10 ether, feeRecipient: TREASURY, feeBps: 200
            })
        );
        token = mining.token();
        lots = mining.lots();
    }

    function test_capIs21Million() public view {
        assertEq(token.cap(), 21_000_000 ether);
        assertEq(token.name(), "ProofMint");
        assertEq(token.symbol(), "PROOF");
        assertEq(token.decimals(), 18);
    }

    function test_epochTimingAndStart() public view {
        assertEq(mining.epochLength(), 1 hours);
        assertEq(mining.submissionGrace(), 10 minutes);
        assertEq(mining.genesis(), block.timestamp + 48 hours);
        assertEq(mining.tableSize(), 1 << 26);
        assertEq(mining.minDifficultyFloor(), 1 << 28);
        assertEq(mining.targetSubmissions(), 200);
    }

    function test_rewardScheduleAndHalvingBoundary() public view {
        assertEq(mining.epochReward(0), 300 ether);
        assertEq(mining.epochReward(H - 1), 300 ether);
        assertEq(mining.epochReward(H), 150 ether);
        assertEq(mining.epochReward(2 * H), 75 ether);
        // 35,000 hourly epochs = 1,458.33 days ~ 3.99 years per halving period
        assertEq(H * 3600 / 1 days, 1458);
    }

    function test_firstYearEmission() public view {
        uint256 epochsPerYear = 8766; // 365.25 days x 24
        uint256 year1;
        for (uint256 e; e < epochsPerYear; e += 1) {
            year1 += mining.epochReward(e);
        }
        assertEq(year1, 2_629_800 ether); // 12.52% of the cap, if every epoch is mined
    }

    /// Total that can ever be minted: H x sum(R >> k) over all halvings. It is strictly below the cap
    /// because each halving rounds down; nothing is minted for epochs nobody mines.
    function test_totalMintableNeverExceedsCap() public {
        uint256 total;
        for (uint256 k; k < 256; ++k) {
            uint256 r = mining.epochReward(k * H);
            if (r == 0) break;
            total += r * H;
        }
        assertLe(total, token.cap());
        assertGt(total, token.cap() - 1 ether); // rounding loss is negligible (< 1 PROOF)
        emit log_named_uint("total mintable (wei)", total);
    }

    function test_twoPercentMiningFeeToTreasuryWallet() public view {
        assertEq(mining.feeBps(), 200);
        assertEq(mining.feeRecipient(), TREASURY);
        assertEq(mining.MAX_FEE_BPS(), 1_000);
    }

    function test_lotPlaceholderIs10Proof() public view {
        assertEq(lots.lotSize(), 10 ether);
        assertEq(mining.epochReward(0) / lots.lotSize(), 30); // at most 30 lots per epoch at the initial reward
    }
}
