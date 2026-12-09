// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {ProofMining} from "../src/ProofMining.sol";
import {ProofToken} from "../src/ProofToken.sol";
import {MiningLots} from "../src/MiningLots.sol";
import {LotMarket} from "../src/LotMarket.sol";
import {PoolPayout, IMiningLotsWithdraw} from "../src/PoolPayout.sol";
import {MockERC20} from "./mocks/MockERC20.sol";

/// Lot marketplace and pool payouts against the real ProofMining + MiningLots (lots mode).
contract LotMarketTest is Test {
    ProofMining internal mining;
    ProofToken internal token;
    MiningLots internal lots;
    LotMarket internal market;
    MockERC20 internal usdt;

    address internal treasury = makeAddr("treasury");
    address internal miner = makeAddr("miner");
    address internal buyer = makeAddr("buyer");
    address internal other = makeAddr("other");
    uint256 internal constant REWARD = 50 ether;
    uint256 internal constant LOT = REWARD / 100;
    uint256 internal T0;
    uint64 internal nonceSeq;

    function setUp() public {
        vm.warp(1_800_000_000);
        T0 = block.timestamp;
        mining = new ProofMining(
            ProofMining.Config({
                epochLength: 600, submissionGrace: 120, tableSize: 1 << 26, initialEpochReward: REWARD,
                halvingInterval: 1000, minDifficultyFloor: 1, targetSubmissions: 1_000_000, startTime: 0,
                tokenName: "ProofMint", tokenSymbol: "PROOF", lotSize: LOT, feeRecipient: address(0), feeBps: 0, maxSupply: 0, tierHashrate: new uint256[](0), tierReward: new uint256[](0)
            })
        );
        token = mining.token();
        lots = mining.lots();
        usdt = new MockERC20("Tether", "USDT", 18);
        address[] memory q = new address[](1);
        q[0] = address(usdt);
        market = new LotMarket(IERC721(address(lots)), treasury, 50, q);
        mining.openEpoch();
        mining.submit(0, miner, 0, ++nonceSeq, 1);
        vm.warp(T0 + 600 + 120);
        mining.claim(0, miner);
        vm.prank(miner);
        lots.issueLots(10); // lots 1..10
        usdt.mint(buyer, 1_000_000 ether);
        usdt.mint(other, 1_000_000 ether);
        vm.prank(buyer);
        usdt.approve(address(market), type(uint256).max);
        vm.prank(other);
        usdt.approve(address(market), type(uint256).max);
        vm.prank(miner);
        lots.setApprovalForAll(address(market), true);
    }

    function _ids(uint256 a, uint256 b) internal pure returns (uint256[] memory x) {
        x = new uint256[](2);
        (x[0], x[1]) = (a, b);
    }

    function test_listBuyPaysSellerAndTreasury() public {
        vm.prank(miner);
        market.list(1, address(usdt), 100 ether, 0);
        assertEq(lots.ownerOf(1), address(market));
        vm.prank(buyer);
        market.buyListing(1, 100.5 ether, block.timestamp);
        assertEq(lots.ownerOf(1), buyer);
        assertEq(usdt.balanceOf(miner), 100 ether);
        assertEq(usdt.balanceOf(treasury), 0.5 ether);
        vm.prank(buyer);
        lots.redeem(1); // bought lot is redeemable by its new owner
        assertEq(token.balanceOf(buyer), LOT);
    }

    function test_buySlippageAndExpiry() public {
        vm.prank(miner);
        market.list(2, address(usdt), 100 ether, uint64(block.timestamp + 100));
        vm.prank(buyer);
        vm.expectRevert(LotMarket.PriceAboveMax.selector);
        market.buyListing(2, 100.4 ether, block.timestamp);
        vm.warp(block.timestamp + 100);
        vm.prank(buyer);
        vm.expectRevert(LotMarket.ExpiredOrder.selector);
        market.buyListing(2, 200 ether, block.timestamp);
        vm.prank(other);
        market.cancelListing(2); // expired: anyone can return it to the seller
        assertEq(lots.ownerOf(2), miner);
    }

    function test_onlySellerCancelsActiveListing() public {
        vm.prank(miner);
        market.list(3, address(usdt), 1 ether, 0);
        vm.prank(other);
        vm.expectRevert(LotMarket.NotSeller.selector);
        market.cancelListing(3);
        vm.prank(miner);
        market.cancelListing(3);
        assertEq(lots.ownerOf(3), miner);
        vm.prank(buyer);
        vm.expectRevert(LotMarket.NotListed.selector);
        market.buyListing(3, 10 ether, block.timestamp);
    }

    function test_cannotListSomeoneElsesLot() public {
        vm.prank(other);
        vm.expectRevert();
        market.list(4, address(usdt), 1 ether, 0);
    }

    function test_bidForAnyLotFilledBySeller() public {
        vm.prank(buyer);
        uint256 bidId = market.placeBid(address(usdt), 80 ether, 3, 0);
        assertEq(usdt.balanceOf(address(market)), 240 ether);
        vm.prank(miner);
        market.sellToBid(bidId, _ids(5, 7), 79 ether, block.timestamp);
        assertEq(lots.ownerOf(5), buyer);
        assertEq(lots.ownerOf(7), buyer);
        assertEq(usdt.balanceOf(miner), 2 * (80 ether - 0.4 ether));
        assertEq(usdt.balanceOf(treasury), 2 * 0.4 ether);
        (,,, uint64 remaining,) = market.bids(bidId);
        assertEq(remaining, 1);
        vm.prank(buyer);
        market.cancelBid(bidId);
        assertEq(usdt.balanceOf(address(market)), 0);
        assertEq(usdt.balanceOf(buyer), 1_000_000 ether - 160 ether);
    }

    function test_bidCannotBeOverfilledOrUnderpriced() public {
        vm.prank(buyer);
        uint256 bidId = market.placeBid(address(usdt), 10 ether, 1, 0);
        vm.prank(miner);
        vm.expectRevert(LotMarket.BidExhausted.selector);
        market.sellToBid(bidId, _ids(5, 6), 0, block.timestamp);
        vm.prank(miner);
        vm.expectRevert(LotMarket.PriceBelowMin.selector);
        uint256[] memory one = new uint256[](1);
        one[0] = 5;
        market.sellToBid(bidId, one, 10 ether, block.timestamp);
        vm.prank(other); // does not own lot 5
        vm.expectRevert();
        market.sellToBid(bidId, one, 0, block.timestamp);
    }

    function test_constructorRejectsExcessiveFee() public {
        address[] memory q = new address[](0);
        vm.expectRevert(LotMarket.InvalidConfig.selector);
        new LotMarket(IERC721(address(lots)), treasury, 101, q);
    }

    /// Escrow conservation: quote tokens in the market always equal the sum of open bid escrows.
    function testFuzz_bidEscrowConservation(uint64 qty, uint128 price, uint8 sold) public {
        qty = uint64(bound(qty, 1, 10));
        price = uint128(bound(price, 1, 1e23)); // buyer holds 1e24: qty <= 10 lots always affordable
        vm.prank(buyer);
        uint256 bidId = market.placeBid(address(usdt), price, qty, 0);
        uint256 n = bound(sold, 0, qty);
        if (n > 0) {
            uint256[] memory ids = new uint256[](n);
            for (uint256 i; i < n; ++i) ids[i] = i + 1;
            vm.prank(miner);
            market.sellToBid(bidId, ids, 0, block.timestamp);
        }
        assertEq(usdt.balanceOf(address(market)), uint256(price) * (qty - n));
    }

    /// Pools mine with a PoolPayout as beneficiary; rewards are credited in MiningLots and pulled as PROOF.
    function test_poolPayoutPullsEntitlementFromLots() public {
        PoolPayout pool = new PoolPayout(IERC20(address(token)), other, 100, IMiningLotsWithdraw(address(lots)));
        vm.warp(T0 + 600);
        mining.openEpoch();
        mining.submit(1, address(pool), 0, ++nonceSeq, 1);
        vm.warp(T0 + 1200 + 120);
        mining.claim(1, address(pool));
        assertEq(lots.progress(address(pool)), REWARD);
        assertEq(pool.pullFromLots(), REWARD);
        assertEq(token.balanceOf(address(pool)), REWARD);
        assertEq(pool.unallocated(), REWARD);
    }
}
