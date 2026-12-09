// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {ProofMining} from "../src/ProofMining.sol";
import {ProofToken} from "../src/ProofToken.sol";

/// Participation-tiered emission: claims pay the reward assigned when the epoch opened, the fee applies on
/// top, total supply never exceeds the cap, and bad tier configurations are rejected.
contract ParticipationTiersTest is Test {
    uint256 internal constant EPOCH = 4; // short epochs keep the work needed for each tier small
    uint256 internal constant GRACE = 2;
    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");
    address internal treasury = makeAddr("treasury");
    uint256 internal T0;
    uint64 internal nonceSeq;

    function _cfg(uint256 cap, uint256[] memory hs, uint256[] memory rw) internal view returns (ProofMining.Config memory) {
        return ProofMining.Config({
            epochLength: uint64(EPOCH), submissionGrace: uint64(GRACE), tableSize: 1 << 16, initialEpochReward: 50 ether,
            halvingInterval: type(uint64).max, minDifficultyFloor: 1, targetSubmissions: 1_000_000, startTime: 0, tokenName: "ProofMint",
            tokenSymbol: "PROOF", lotSize: 0, feeRecipient: treasury, feeBps: 200, maxSupply: cap, tierHashrate: hs, tierReward: rw
        });
    }

    function _two(uint256 a, uint256 b) internal pure returns (uint256[] memory x) {
        x = new uint256[](2);
        (x[0], x[1]) = (a, b);
    }

    function setUp() public {
        vm.warp(1_800_000_000);
        T0 = block.timestamp;
    }

    function _work(ProofMining m, uint256 epoch, address who, uint256 units) internal {
        for (uint256 i; i < units; ++i) m.submit(epoch, who, 0, ++nonceSeq, 1);
    }

    function test_claimsPayTheTierAssignedAtOpen() public {
        // 1 unit of work per second (4 per epoch) unlocks the 200 PROOF tier.
        ProofMining m = new ProofMining(_cfg(10_000 ether, _two(1, 1_000), _two(200 ether, 2_000 ether)));
        ProofToken t = m.token();
        m.openEpoch(); // epoch 0: base 50
        assertEq(m.epochState(0).reward, 50 ether);
        _work(m, 0, alice, 4); // 4 work / 4 s = 1 H/s
        vm.warp(T0 + EPOCH);
        m.openEpoch(); // epoch 1: tier 1
        assertEq(m.epochState(1).reward, 200 ether);
        _work(m, 1, alice, 3);
        _work(m, 1, bob, 1);
        vm.warp(T0 + 2 * EPOCH + GRACE);
        assertEq(m.claim(0, alice), 50 ether * 98 / 100);
        assertEq(m.claim(1, alice), 150 ether * 98 / 100); // 3/4 of 200, net of the 2% fee
        assertEq(m.claim(1, bob), 50 ether * 98 / 100);
        assertEq(t.balanceOf(treasury), (50 ether + 200 ether) * 2 / 100);
        assertEq(t.totalSupply(), 250 ether);
    }

    function test_supplyNeverExceedsCap() public {
        ProofMining m = new ProofMining(_cfg(120 ether, _two(1, 1_000), _two(100 ether, 2_000 ether)));
        ProofToken t = m.token();
        uint256 e;
        for (; e < 6; ++e) {
            vm.warp(T0 + e * EPOCH);
            m.openEpoch();
            _work(m, e, alice, 5);
        }
        assertEq(m.emissionAssigned(), 120 ether); // 50 + 70 (100 trimmed to what was left), then 0
        assertEq(m.epochState(1).reward, 70 ether);
        assertEq(m.epochState(2).reward, 0);
        vm.warp(T0 + 7 * EPOCH);
        for (uint256 i; i < 2; ++i) m.claim(i, alice);
        for (uint256 i = 2; i < 6; ++i) {
            m.claim(i, alice); // zero-reward epochs still settle (nothing minted)
        }
        assertEq(t.totalSupply(), 120 ether);
        assertLe(t.totalSupply(), t.cap());
    }

    function test_badTierConfigsRejected() public {
        vm.expectRevert(ProofMining.InvalidConfig.selector);
        new ProofMining(_cfg(0, _two(5, 5), _two(1 ether, 2 ether))); // not strictly ascending
        vm.expectRevert(ProofMining.InvalidConfig.selector);
        new ProofMining(_cfg(0, _two(5, 6), _two(1 ether, 0))); // zero tier reward
        uint256[] memory one = new uint256[](1);
        one[0] = 5;
        vm.expectRevert(ProofMining.InvalidConfig.selector);
        new ProofMining(_cfg(0, _two(5, 6), one)); // length mismatch
        uint256[] memory nine = new uint256[](9);
        for (uint256 i; i < 9; ++i) nine[i] = i + 1;
        vm.expectRevert(ProofMining.InvalidConfig.selector);
        new ProofMining(_cfg(0, nine, nine)); // more than MAX_TIERS
    }

    /// Random work patterns: assigned emission never exceeds the cap and claims never revert on it.
    /// forge-config: default.fuzz.runs = 32
    function testFuzz_capHolds(uint256 seed) public {
        ProofMining m = new ProofMining(_cfg(500 ether, _two(1, 3), _two(120 ether, 400 ether)));
        for (uint256 e; e < 8; ++e) {
            vm.warp(T0 + e * EPOCH);
            m.openEpoch();
            uint256 units = uint256(keccak256(abi.encode(seed, e))) % 2_000;
            if (units > 0) _work(m, e, e % 2 == 0 ? alice : bob, units % 15 + 1);
            assertLe(m.emissionAssigned(), 500 ether);
        }
        vm.warp(T0 + 9 * EPOCH);
        for (uint256 e; e < 8; ++e) {
            if (m.workOf(e, alice) > 0) m.claim(e, alice);
            if (m.workOf(e, bob) > 0) m.claim(e, bob);
        }
        assertLe(m.token().totalSupply(), 500 ether);
    }
}
