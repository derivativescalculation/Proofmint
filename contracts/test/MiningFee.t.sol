// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {ProofMining} from "../src/ProofMining.sol";
import {ProofToken} from "../src/ProofToken.sol";
import {MiningLots} from "../src/MiningLots.sol";

/// Mining fee: `feeBps` of every claimed reward is minted to `feeRecipient`; the rest goes to the miner.
contract MiningFeeTest is Test {
    uint256 internal constant EPOCH = 600;
    uint256 internal constant GRACE = 120;
    uint256 internal constant REWARD = 50 ether;
    address internal treasury = makeAddr("treasury");
    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");
    uint256 internal T0;
    uint64 internal nonceSeq;

    function _deploy(uint256 lotSize, address recipient, uint16 bps) internal returns (ProofMining m) {
        m = new ProofMining(
            ProofMining.Config({
                epochLength: uint64(EPOCH), submissionGrace: uint64(GRACE), tableSize: 1 << 16, initialEpochReward: REWARD,
                halvingInterval: 1000, minDifficultyFloor: 1, targetSubmissions: 8, startTime: 0, tokenName: "ProofMint",
                tokenSymbol: "PROOF", lotSize: lotSize, feeRecipient: recipient, feeBps: bps, maxSupply: 0, tierHashrate: new uint256[](0), tierReward: new uint256[](0)
            })
        );
    }

    function setUp() public {
        vm.warp(1_800_000_000);
        T0 = block.timestamp;
    }

    function _work(ProofMining m, uint256 epoch, address who, uint256 units) internal {
        for (uint256 i; i < units; ++i) {
            m.submit(epoch, who, 0, ++nonceSeq, 1);
        }
    }

    function _settle(uint256 epoch) internal {
        vm.warp(T0 + (epoch + 1) * EPOCH + GRACE);
    }

    function test_twoPercentFeeWithLots() public {
        ProofMining m = _deploy(REWARD / 100, treasury, 200);
        ProofToken t = m.token();
        MiningLots l = m.lots();
        m.openEpoch();
        _work(m, 0, alice, 3);
        _work(m, 0, bob, 1);
        assertEq(m.pendingReward(0, alice), REWARD * 3 / 4 * 98 / 100); // the estimate is net of the fee
        _settle(0);
        vm.expectEmit(true, true, true, true, address(m));
        emit ProofMining.MiningFee(0, alice, treasury, REWARD * 3 / 4 * 2 / 100);
        uint256 net = m.claim(0, alice);
        assertEq(net, REWARD * 3 / 4 * 98 / 100);
        assertEq(t.balanceOf(treasury), REWARD * 3 / 4 * 2 / 100); // fee paid as plain PROOF
        assertEq(l.progress(alice), net); // miner's share credited to lots, fully backed
        assertEq(t.balanceOf(address(l)), net);
        m.claim(0, bob);
        assertEq(t.totalSupply(), REWARD); // the epoch emission is unchanged: fee + miners == reward
        assertEq(t.balanceOf(treasury), REWARD * 2 / 100);
    }

    function test_twoPercentFeeWithoutLots() public {
        ProofMining m = _deploy(0, treasury, 200);
        m.openEpoch();
        _work(m, 0, alice, 1);
        _settle(0);
        m.claim(0, alice);
        assertEq(m.token().balanceOf(alice), REWARD * 98 / 100);
        assertEq(m.token().balanceOf(treasury), REWARD * 2 / 100);
    }

    function test_zeroFeeLeavesClaimsUnchanged() public {
        ProofMining m = _deploy(0, address(0), 0);
        m.openEpoch();
        _work(m, 0, alice, 1);
        _settle(0);
        vm.recordLogs();
        assertEq(m.claim(0, alice), REWARD);
        assertEq(vm.getRecordedLogs().length, 2); // Transfer (mint) + Claimed: no MiningFee event
        assertEq(m.token().balanceOf(alice), REWARD);
    }

    function test_feeConfigBounds() public {
        vm.expectRevert(ProofMining.InvalidConfig.selector);
        _deploy(0, treasury, 1_001); // above MAX_FEE_BPS (10%)
        vm.expectRevert(ProofMining.InvalidConfig.selector);
        _deploy(0, address(0), 200); // a fee needs a recipient
        ProofMining m = _deploy(0, treasury, 1_000);
        assertEq(m.feeBps(), 1_000);
        assertEq(m.feeRecipient(), treasury);
    }

    /// Fee and miner share always add up to the miner's pro-rata share; nothing is created or lost.
    function testFuzz_feeSplitConserves(uint16 bps, uint8 aUnits, uint8 bUnits) public {
        bps = uint16(bound(bps, 0, 1_000));
        aUnits = uint8(bound(aUnits, 1, 20));
        bUnits = uint8(bound(bUnits, 1, 20));
        ProofMining m = _deploy(0, treasury, bps);
        m.openEpoch();
        _work(m, 0, alice, aUnits);
        _work(m, 0, bob, bUnits);
        _settle(0);
        uint256 na = m.claim(0, alice);
        uint256 nb = m.claim(0, bob);
        ProofToken t = m.token();
        assertEq(t.balanceOf(alice) + t.balanceOf(bob) + t.balanceOf(treasury), t.totalSupply());
        assertLe(t.totalSupply(), REWARD);
        assertGe(t.totalSupply(), REWARD - 2); // at most 1 wei of mulDiv rounding dust per claim
        uint256 shareA = REWARD * aUnits / (uint256(aUnits) + bUnits);
        assertEq(na, t.balanceOf(alice));
        assertEq(na, shareA - shareA * bps / 10_000);
        assertEq(nb, t.balanceOf(bob));
    }
}
