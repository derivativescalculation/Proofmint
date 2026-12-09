// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {ProofMining} from "../src/ProofMining.sol";
import {ProofToken} from "../src/ProofToken.sol";
import {MiningLots} from "../src/MiningLots.sol";

/// Verifies the $PROOF launch parameters (tools/deploy.py preset `mainnet-launch`, D-020): participation-tiered
/// emission with a 21M cap, no halving, 2% mining fee, 10 PROOF lots.
contract LaunchParametersTest is Test {
    ProofMining internal mining;
    ProofToken internal token;
    MiningLots internal lots;

    uint256 internal constant BASE = 500 ether; // < 4.5 GH/s (about 1-100 GPUs at 45 MH/s)
    uint256 internal constant TIER1_HS = 4_500_000_000; // 4.5 GH/s (about 100 GPUs)
    uint256 internal constant TIER1 = 2_000 ether;
    uint256 internal constant TIER2_HS = 45_000_000_000; // 45 GH/s (about 1,000 GPUs)
    uint256 internal constant TIER2 = 20_000 ether;
    uint256 internal constant CAP = 21_000_000 ether;
    address internal constant TREASURY = 0x23092ad06aFA77eb3e49fBfF9eFc15e364FF7bb6; // treasury wallet
    uint256 internal T0;

    function setUp() public {
        vm.warp(1_800_000_000);
        uint256[] memory hs = new uint256[](2);
        uint256[] memory rw = new uint256[](2);
        (hs[0], hs[1], rw[0], rw[1]) = (TIER1_HS, TIER2_HS, TIER1, TIER2);
        mining = new ProofMining(
            ProofMining.Config({
                epochLength: 3600, submissionGrace: 600, tableSize: 1 << 26, initialEpochReward: BASE,
                halvingInterval: type(uint64).max, minDifficultyFloor: 1 << 28, targetSubmissions: 200,
                startTime: uint64(block.timestamp + 48 hours), tokenName: "ProofMint", tokenSymbol: "PROOF",
                lotSize: 10 ether, feeRecipient: TREASURY, feeBps: 200, maxSupply: CAP, tierHashrate: hs, tierReward: rw
            })
        );
        token = mining.token();
        lots = mining.lots();
        T0 = mining.genesis();
    }

    // EpochState lives in mapping slot 0: challenge, minDifficulty, totalWork, submissions, reward.
    function _setWork(uint256 epoch, uint256 work) internal {
        vm.store(address(mining), bytes32(uint256(keccak256(abi.encode(epoch, uint256(0)))) + 2), bytes32(work));
        assertEq(mining.epochState(epoch).totalWork, work); // guards against storage layout drift
    }

    function _open(uint256 epoch) internal returns (uint256 reward) {
        vm.warp(T0 + epoch * 3600);
        mining.openEpoch();
        assertEq(mining.lastOpenedEpoch(), epoch);
        reward = mining.epochState(epoch).reward;
    }

    function test_capAndIdentity() public view {
        assertEq(token.cap(), CAP);
        assertEq(mining.maxSupply(), CAP);
        assertEq(token.name(), "ProofMint");
        assertEq(token.symbol(), "PROOF");
    }

    function test_epochTimingAndStart() public view {
        assertEq(mining.epochLength(), 1 hours);
        assertEq(mining.submissionGrace(), 10 minutes);
        assertEq(mining.genesis(), block.timestamp + 48 hours);
        assertEq(mining.tableSize(), 1 << 26);
        assertEq(mining.minDifficultyFloor(), 1 << 28);
    }

    function test_tiersAndNoHalving() public view {
        (uint256[] memory hs, uint256[] memory rw) = mining.tiers();
        assertEq(hs.length, 2);
        assertEq(hs[0], TIER1_HS);
        assertEq(hs[1], TIER2_HS);
        assertEq(rw[0], TIER1);
        assertEq(rw[1], TIER2);
        assertEq(mining.epochReward(0), BASE);
        assertEq(mining.epochReward(10_000_000), BASE); // no halving
        assertEq(mining.tierReward(0, TIER1_HS - 1), BASE);
        assertEq(mining.tierReward(0, TIER1_HS), TIER1);
        assertEq(mining.tierReward(0, TIER2_HS - 1), TIER1);
        assertEq(mining.tierReward(0, TIER2_HS), TIER2);
    }

    function test_rewardFollowsPreviousEpochHashrate() public {
        assertEq(_open(0), BASE); // nothing measured yet
        _setWork(0, TIER1_HS * 3600);
        vm.expectEmit(true, false, false, false, address(mining));
        emit ProofMining.EpochOpened(1, 0, 0, 0, 0, TIER1_HS, TIER1);
        assertEq(_open(1), TIER1);
        _setWork(1, TIER2_HS * 3600);
        assertEq(_open(2), TIER2);
        _setWork(2, TIER2_HS * 3600 - 1); // just below 45 GH/s
        assertEq(_open(3), TIER1);
        _setWork(3, TIER2_HS * 3600);
        assertEq(_open(5), BASE); // idle epoch 4 in between: back to the base tier
        assertEq(mining.emissionAssigned(), BASE + TIER1 + TIER2 + TIER1 + BASE);
    }

    function test_emissionStopsAtTheCap() public {
        _open(0);
        // Jump close to the cap: 1,000 PROOF left (emissionAssigned is storage slot 8).
        vm.store(address(mining), bytes32(uint256(8)), bytes32(CAP - 1_000 ether));
        assertEq(mining.emissionAssigned(), CAP - 1_000 ether);
        _setWork(0, TIER2_HS * 3600);
        assertEq(_open(1), 1_000 ether); // a 20,000 tier trimmed to what is left
        assertEq(mining.emissionAssigned(), CAP);
        _setWork(1, TIER2_HS * 3600);
        assertEq(_open(2), 0); // mining is over: epochs still open, but pay nothing
        (uint256 next,) = mining.projectedNextReward();
        assertEq(next, 0);
    }

    /// Days until the cap is used up if a tier held constant (informational).
    function test_capLifetimeByTier() public pure {
        assertEq(CAP / BASE / 24, 1750); // at 500 PROOF/hour (about 4.8 years)
        assertEq(CAP / TIER1 / 24, 437); // at 2,000 PROOF/hour
        assertEq(CAP / TIER2 / 24, 43); // at 20,000 PROOF/hour
    }

    function test_twoPercentMiningFeeToTreasuryWallet() public view {
        assertEq(mining.feeBps(), 200);
        assertEq(mining.feeRecipient(), TREASURY);
    }

    function test_lotSize() public view {
        assertEq(lots.lotSize(), 10 ether);
    }
}
