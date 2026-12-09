// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {IERC721Errors} from "@openzeppelin/contracts/interfaces/draft-IERC6093.sol";
import {ProofMining} from "../src/ProofMining.sol";
import {ProofToken} from "../src/ProofToken.sol";
import {MiningLots} from "../src/MiningLots.sol";

contract MiningLotsTest is Test {
    ProofMining internal mining;
    ProofToken internal token;
    MiningLots internal lots;

    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");
    address internal carol = makeAddr("carol");

    uint256 internal constant EPOCH = 600;
    uint256 internal constant GRACE = 120;
    uint256 internal constant REWARD = 50 ether;
    uint256 internal constant LOT = REWARD / 100; // test value: 1% of one epoch's emission
    uint256 internal T0;

    function setUp() public {
        vm.warp(1_800_000_000);
        T0 = block.timestamp;
        mining = new ProofMining(
            ProofMining.Config({
                epochLength: uint64(EPOCH),
                submissionGrace: uint64(GRACE),
                tableSize: 1 << 26,
                initialEpochReward: REWARD,
                halvingInterval: 1000,
                minDifficultyFloor: 1,
                targetSubmissions: 1_000_000,
                startTime: 0,
                tokenName: "ProofMint",
                tokenSymbol: "PROOF",
                lotSize: LOT, feeRecipient: address(0), feeBps: 0, maxSupply: 0, tierHashrate: new uint256[](0), tierReward: new uint256[](0)
            })
        );
        token = mining.token();
        lots = mining.lots();
        mining.openEpoch();
    }

    /// One difficulty-`d` unit of work for `who` in `epoch` (difficulty 1 accepts any nonce).
    uint64 internal nonceSeq;

    function _work(uint256 epoch, address who, uint256 units) internal {
        for (uint256 i; i < units; ++i) {
            mining.submit(epoch, who, 0, ++nonceSeq, 1);
        }
    }

    function _settle(uint256 epoch) internal {
        vm.warp(T0 + (epoch + 1) * EPOCH + GRACE);
    }

    function _toEpoch(uint256 e) internal {
        vm.warp(T0 + e * EPOCH);
        mining.openEpoch();
    }

    // ------------------------------------------------------------------ wiring

    function test_wiringIsImmutableAndExclusive() public view {
        assertEq(lots.mining(), address(mining));
        assertEq(address(lots.token()), address(token));
        assertEq(lots.lotSize(), LOT);
        assertEq(lots.name(), "ProofMint Mining Lot");
        assertEq(lots.symbol(), "PMLOT");
    }

    function test_onlyMiningCanCredit() public {
        vm.expectRevert(MiningLots.OnlyMining.selector);
        lots.credit(alice, 1 ether, 0);
    }

    // ------------------------------------------------------------------ claim -> credit

    function test_claimCreditsLotsInsteadOfMintingToAccount() public {
        _work(0, alice, 3);
        _work(0, bob, 1);
        _settle(0);
        assertEq(mining.claim(0, alice), REWARD * 3 / 4);
        assertEq(token.balanceOf(alice), 0);
        assertEq(lots.progress(alice), REWARD * 3 / 4);
        assertEq(lots.credited(alice), REWARD * 3 / 4);
        assertEq(token.balanceOf(address(lots)), REWARD * 3 / 4);
        vm.expectRevert(ProofMining.AlreadyClaimed.selector); // no duplicate reward
        mining.claim(0, alice);
    }

    function test_thirdPartyClaimStillCreditsTheAccount() public {
        _work(0, alice, 1);
        _settle(0);
        vm.prank(carol);
        mining.claim(0, alice);
        assertEq(lots.progress(alice), REWARD);
        assertEq(lots.progress(carol), 0);
    }

    // ------------------------------------------------------------------ issuance

    function test_issueLotsUniqueIdsAndProvenance() public {
        _work(0, alice, 1);
        _settle(0);
        mining.claim(0, alice);
        vm.prank(alice);
        (uint256 first, uint256 count) = lots.issueLots(3);
        assertEq(first, 1);
        assertEq(count, 3);
        assertEq(lots.progress(alice), REWARD - 3 * LOT);
        for (uint256 i; i < 3; ++i) {
            assertEq(lots.ownerOf(first + i), alice);
            MiningLots.Lot memory l = lots.lotInfo(first + i);
            assertEq(l.miner, alice);
            assertEq(l.entitlementStart, i * LOT);
        }
        vm.prank(alice);
        (uint256 first2, uint256 count2) = lots.issueLots(type(uint256).max);
        assertEq(first2, 4);
        assertEq(count2, 97); // 100 lots per full epoch reward at 1%
        assertEq(lots.outstanding(), 100);
        assertEq(lots.nextLotId(), 101);
        assertEq(lots.progress(alice), 0);
        vm.prank(alice);
        vm.expectRevert(MiningLots.NothingToIssue.selector);
        lots.issueLots(1);
    }

    function test_remainderCarriesForwardAcrossEpochs() public {
        // Epoch 0: alice earns 1/3 of the reward -> 33.33 lots worth; epoch 1: 2/3 of a halved? no, same reward.
        _work(0, alice, 1);
        _work(0, bob, 2);
        _toEpoch(1);
        _work(1, alice, 2);
        _work(1, bob, 1);
        _settle(1);
        mining.claim(0, alice);
        mining.claim(1, alice);
        uint256 total = REWARD / 3 + REWARD * 2 / 3; // floor rounding per epoch
        assertEq(lots.progress(alice), total);
        vm.prank(alice);
        (, uint256 count) = lots.issueLots(type(uint256).max);
        assertEq(count, total / LOT);
        assertEq(lots.progress(alice), total % LOT); // carried, not lost
        uint256 rem = lots.progress(alice);
        vm.prank(alice);
        lots.withdraw(rem, alice);
        assertEq(token.balanceOf(alice), rem);
        assertEq(lots.progress(alice), 0);
        assertEq(lots.consumed(alice), lots.credited(alice));
    }

    // ------------------------------------------------------------------ direct PROOF

    function test_directWithdrawalOfEverything() public {
        _work(0, alice, 1);
        _settle(0);
        mining.claim(0, alice);
        vm.prank(alice);
        lots.withdraw(REWARD, bob); // to any address the account chooses
        assertEq(token.balanceOf(bob), REWARD);
        assertEq(token.balanceOf(address(lots)), 0);
        vm.prank(alice);
        vm.expectRevert(MiningLots.InsufficientProgress.selector);
        lots.withdraw(1, alice);
        vm.prank(alice);
        vm.expectRevert(MiningLots.ZeroAmount.selector);
        lots.withdraw(0, alice);
    }

    function test_thirdPartyCannotIssueOrWithdrawForAccount() public {
        _work(0, alice, 1);
        _settle(0);
        mining.claim(0, alice);
        vm.startPrank(carol);
        vm.expectRevert(MiningLots.NothingToIssue.selector); // acts on carol's own (empty) progress
        lots.issueLots(10);
        vm.expectRevert(MiningLots.InsufficientProgress.selector);
        lots.withdraw(1, carol);
        vm.stopPrank();
        assertEq(lots.progress(alice), REWARD);
    }

    // ------------------------------------------------------------------ redemption

    function test_redeemOnceBurnsAndPaysOwner() public {
        _work(0, alice, 1);
        _settle(0);
        mining.claim(0, alice);
        vm.startPrank(alice);
        (uint256 id,) = lots.issueLots(1);
        lots.redeem(id);
        vm.stopPrank();
        assertEq(token.balanceOf(alice), LOT);
        assertTrue(lots.isRedeemed(id));
        assertEq(lots.outstanding(), 0);
        assertEq(lots.lotInfo(id).miner, alice); // provenance survives redemption
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(IERC721Errors.ERC721NonexistentToken.selector, id));
        lots.redeem(id); // double redemption impossible
    }

    function test_transferredLotIsRedeemedByNewOwnerOnly() public {
        _work(0, alice, 1);
        _settle(0);
        mining.claim(0, alice);
        vm.startPrank(alice);
        (uint256 id,) = lots.issueLots(2);
        lots.transferFrom(alice, bob, id);
        vm.expectRevert(MiningLots.NotAuthorized.selector);
        lots.redeem(id); // previous owner cannot redeem
        vm.stopPrank();
        vm.prank(bob);
        lots.approve(carol, id);
        vm.prank(carol);
        lots.redeem(id); // approved operator redeems; PROOF goes to the owner
        assertEq(token.balanceOf(bob), LOT);
        assertEq(token.balanceOf(carol), 0);
        assertEq(lots.lotInfo(id).miner, alice);
    }

    function test_redeemMany() public {
        _work(0, alice, 1);
        _settle(0);
        mining.claim(0, alice);
        vm.startPrank(alice);
        (uint256 first, uint256 n) = lots.issueLots(5);
        uint256[] memory ids = new uint256[](n);
        for (uint256 i; i < n; ++i) ids[i] = first + i;
        lots.redeemMany(ids);
        vm.stopPrank();
        assertEq(token.balanceOf(alice), 5 * LOT);
        assertEq(lots.totalRedeemed(), 5);
    }

    function test_redeemNonexistentReverts() public {
        vm.expectRevert(abi.encodeWithSelector(IERC721Errors.ERC721NonexistentToken.selector, 7));
        lots.redeem(7);
    }

    // ------------------------------------------------------------------ supply accounting

    function test_supplyEqualsCirculatingPlusLotsBacking() public {
        _work(0, alice, 1);
        _work(0, bob, 1);
        _settle(0);
        mining.claim(0, alice);
        mining.claim(0, bob);
        vm.startPrank(alice);
        lots.issueLots(10);
        lots.redeem(1);
        lots.withdraw(1 ether, alice);
        vm.stopPrank();
        uint256 circulating = token.balanceOf(alice) + token.balanceOf(bob);
        assertEq(token.totalSupply(), circulating + token.balanceOf(address(lots)));
        assertEq(token.balanceOf(address(lots)), lots.outstanding() * LOT + lots.progress(alice) + lots.progress(bob));
        assertLe(token.totalSupply(), token.cap());
    }

    function test_tokenURIIsOnChainJson() public {
        _work(0, alice, 1);
        _settle(0);
        mining.claim(0, alice);
        vm.prank(alice);
        lots.issueLots(1);
        string memory uri = lots.tokenURI(1);
        assertEq(bytes(uri).length > 40, true);
        assertEq(_startsWith(uri, "data:application/json;base64,"), true);
    }

    function _startsWith(string memory s, string memory p) internal pure returns (bool) {
        bytes memory a = bytes(s);
        bytes memory b = bytes(p);
        if (a.length < b.length) return false;
        for (uint256 i; i < b.length; ++i) if (a[i] != b[i]) return false;
        return true;
    }

    /// Any split of an entitlement into lots, withdrawals and remainder conserves it exactly.
    function testFuzz_conservation(uint8 workA, uint8 workB, uint8 issue, uint96 withdrawAmt) public {
        uint256 a = bound(workA, 1, 20);
        uint256 b = bound(workB, 0, 20);
        _work(0, alice, a);
        _work(0, bob, b);
        _settle(0);
        mining.claim(0, alice);
        uint256 entitled = lots.credited(alice);
        vm.startPrank(alice);
        uint256 issued;
        if (entitled / LOT > 0) {
            (, issued) = lots.issueLots(bound(issue, 1, 200));
        }
        uint256 w = bound(withdrawAmt, 0, lots.progress(alice));
        if (w > 0) lots.withdraw(w, alice);
        vm.stopPrank();
        assertEq(issued * LOT + w + lots.progress(alice), entitled);
        assertEq(token.balanceOf(address(lots)), lots.outstanding() * LOT + lots.progress(alice));
    }
}
