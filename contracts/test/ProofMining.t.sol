// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {ProofMining} from "../src/ProofMining.sol";
import {ProofToken} from "../src/ProofToken.sol";
import {Autolykos2} from "../src/lib/Autolykos2.sol";

contract ProofMiningTest is Test {
    ProofMining internal mining;
    ProofToken internal token;

    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");
    address internal relayer = makeAddr("relayer");

    uint256 internal constant EPOCH = 600;
    uint256 internal constant GRACE = 120;
    uint256 internal constant REWARD = 50 ether;
    uint32 internal constant N = 1 << 26;

    function setUp() public {
        vm.warp(1_800_000_000);
        mining = new ProofMining(
            ProofMining.Config({
                epochLength: uint64(EPOCH),
                submissionGrace: uint64(GRACE),
                tableSize: N,
                initialEpochReward: REWARD,
                halvingInterval: 1000,
                minDifficultyFloor: 1,
                targetSubmissions: 4,
                startTime: 0,
                tokenName: "ProofMint",
                tokenSymbol: "PROOF",
                lotSize: 0, feeRecipient: address(0), feeBps: 0, maxSupply: 0, tierHashrate: new uint256[](0), tierReward: new uint256[](0)
            })
        );
        token = mining.token();
        mining.openEpoch();
    }

    /// Brute-forces a nonce meeting `difficulty` for (epoch, beneficiary, tip), starting at `start`.
    function _mine(uint256 epoch, address beneficiary, uint16 tip, uint256 difficulty, uint64 start)
        internal
        view
        returns (uint64 nonce)
    {
        bytes32 header = mining.jobHeader(epoch, beneficiary, tip, difficulty);
        uint256 target = type(uint256).max / difficulty;
        for (nonce = start;; ++nonce) {
            if (Autolykos2.hit(header, nonce, uint32(epoch), N) < target) return nonce;
        }
    }

    function test_tokenIsCappedAndOnlyMiningCanMint() public {
        assertEq(token.cap(), 2 * REWARD * 1000);
        assertEq(token.minter(), address(mining));
        vm.expectRevert(ProofToken.OnlyMinter.selector);
        token.mint(alice, 1);
    }

    function test_validSolutionCreditsWorkAndInscribes() public {
        uint64 nonce = _mine(0, alice, 0, 16, 0);
        vm.prank(alice);
        mining.submit(0, alice, 0, nonce, 16);
        assertEq(mining.workOf(0, alice), 16);
        assertEq(mining.proofCount(), 1);
        assertEq(mining.epochState(0).totalWork, 16);
    }

    function test_rejectsInsufficientWork() public {
        vm.expectRevert(ProofMining.InsufficientWork.selector);
        mining.submit(0, alice, 0, 1, 1 << 128);
    }

    function test_rejectsDuplicateSolution() public {
        uint64 nonce = _mine(0, alice, 0, 4, 0);
        mining.submit(0, alice, 0, nonce, 4);
        vm.expectRevert(ProofMining.DuplicateSolution.selector);
        mining.submit(0, alice, 0, nonce, 4);
    }

    /// A front-runner who copies a mempool solution can only credit the original beneficiary.
    function test_copiedSolutionCannotBeRedirected() public {
        uint64 nonce = _mine(0, alice, 0, 256, 0);
        bytes32 thiefHeader = mining.jobHeader(0, bob, 0, 256);
        assertGe(Autolykos2.hit(thiefHeader, nonce, 0, N), type(uint256).max / 256, "collision: pick another seed");
        vm.prank(bob);
        vm.expectRevert(ProofMining.InsufficientWork.selector);
        mining.submit(0, bob, 0, nonce, 256);
        // Submitting it unchanged just pays Alice.
        vm.prank(bob);
        mining.submit(0, alice, 0, nonce, 256);
        assertEq(mining.workOf(0, alice), 256);
        assertEq(mining.workOf(0, bob), 0);
    }

    function test_relayerTipIsBoundIntoHeader() public {
        uint64 nonce = _mine(0, alice, 500, 8, 0);
        vm.prank(relayer);
        mining.submit(0, alice, 500, nonce, 8);
        assertEq(mining.workOf(0, relayer), 0); // 8 * 5% rounds down to 0
        uint64 nonce2 = _mine(0, alice, 2500, 8, 0);
        vm.prank(relayer);
        mining.submit(0, alice, 2500, nonce2, 8);
        assertEq(mining.workOf(0, relayer), 2);
        assertEq(mining.workOf(0, alice), 8 + 6);
        // Changing the tip invalidates the proof (header changes).
        uint64 nonce3 = _mine(0, alice, 0, 64, 0);
        vm.expectRevert(ProofMining.InsufficientWork.selector);
        mining.submit(0, alice, 10_000, nonce3, 64);
    }

    function test_rewardsSplitProRataAfterGrace() public {
        mining.submit(0, alice, 0, _mine(0, alice, 0, 4, 0), 4);
        mining.submit(0, bob, 0, _mine(0, bob, 0, 12, 0), 12);

        vm.expectRevert(ProofMining.EpochNotFinal.selector);
        mining.claim(0, alice);

        vm.warp(block.timestamp + EPOCH + GRACE);
        assertEq(mining.claim(0, alice), REWARD / 4);
        assertEq(mining.claim(0, bob), REWARD * 3 / 4);
        assertEq(token.balanceOf(alice), REWARD / 4);
        vm.expectRevert(ProofMining.AlreadyClaimed.selector);
        mining.claim(0, alice);
        vm.expectRevert(ProofMining.NothingToClaim.selector);
        mining.claim(0, relayer);
    }

    function test_submissionWindowAndNewEpochChallenge() public {
        bytes32 c0 = mining.epochState(0).challenge;
        uint64 late = _mine(0, alice, 0, 2, 0);

        vm.warp(block.timestamp + EPOCH + 1); // epoch 1, still inside epoch 0's grace window
        mining.openEpoch();
        assertEq(mining.lastOpenedEpoch(), 1);
        bytes32 c1 = mining.epochState(1).challenge;
        assertTrue(c1 != c0 && c1 != bytes32(0));
        mining.submit(0, alice, 0, late, 2);

        vm.warp(block.timestamp + GRACE);
        uint64 tooLate = _mine(0, alice, 0, 2, late + 1);
        vm.expectRevert(ProofMining.SubmissionWindowClosed.selector);
        mining.submit(0, alice, 0, tooLate, 2);
    }

    function test_skippedEpochCannotBeMined() public {
        vm.warp(block.timestamp + 3 * EPOCH);
        mining.openEpoch();
        vm.expectRevert(ProofMining.EpochNotOpen.selector);
        mining.jobHeader(2, alice, 0, 1);
        vm.expectRevert(ProofMining.EpochNotOpen.selector);
        mining.submit(2, alice, 0, 0, 1);
    }

    function test_minDifficultyRetargetsWithinBounds() public {
        for (uint64 i; i < 12; ++i) {
            mining.submit(0, alice, 0, _mine(0, alice, 0, 1, i == 0 ? 0 : i * 1000), 1);
        }
        vm.warp(block.timestamp + EPOCH);
        mining.openEpoch();
        assertEq(mining.epochState(1).minDifficulty, 2); // 12 subs vs target 4 -> x3, clamped to x2

        vm.warp(block.timestamp + EPOCH);
        mining.openEpoch();
        assertEq(mining.epochState(2).minDifficulty, 1); // no subs -> halves, floored at 1

        vm.expectRevert(ProofMining.DifficultyOutOfRange.selector);
        mining.submit(2, alice, 0, 0, 0);
    }

    function test_emissionScheduleNeverExceedsCap() public view {
        uint256 total;
        for (uint256 e; e < 1000 * 120; e += 1000) {
            total += mining.epochReward(e) * 1000;
        }
        assertLe(total, token.cap());
        assertEq(mining.epochReward(999), REWARD);
        assertEq(mining.epochReward(1000), REWARD / 2);
    }

    function test_gasOfSubmit() public {
        uint64 nonce = _mine(0, alice, 0, 2, 0);
        uint256 g = gasleft();
        mining.submit(0, alice, 0, nonce, 2);
        emit log_named_uint("submit() gas, first proof of epoch", g - gasleft());
        uint64 nonce2 = _mine(0, alice, 0, 2, nonce + 1);
        g = gasleft();
        mining.submit(0, alice, 0, nonce2, 2);
        emit log_named_uint("submit() gas, repeat miner", g - gasleft());
    }
}
