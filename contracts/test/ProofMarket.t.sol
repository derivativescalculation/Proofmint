// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {ProofMarket} from "../src/ProofMarket.sol";
import {MockERC20} from "./mocks/MockERC20.sol";

contract ProofMarketTest is Test {
    ProofMarket internal market;
    MockERC20 internal proof;
    MockERC20 internal usdt;
    MockERC20 internal other;

    address internal treasury = makeAddr("treasury");
    address internal maker = makeAddr("maker");
    address internal maker2 = makeAddr("maker2");
    address internal taker = makeAddr("taker");

    uint256 internal constant FEE_BPS = 50; // 0.5%

    function setUp() public {
        proof = new MockERC20("ProofMint", "PROOF", 18);
        usdt = new MockERC20("Tether", "USDT", 18);
        other = new MockERC20("Other", "OTH", 18);
        address[] memory quotes = new address[](1);
        quotes[0] = address(usdt);
        market = new ProofMarket(IERC20(address(proof)), treasury, FEE_BPS, 1e15, quotes);

        for (uint256 i; i < 3; ++i) {
            address a = [maker, maker2, taker][i];
            proof.mint(a, 1_000 ether);
            usdt.mint(a, 1_000_000 ether);
            vm.startPrank(a);
            proof.approve(address(market), type(uint256).max);
            usdt.approve(address(market), type(uint256).max);
            vm.stopPrank();
        }
    }

    function _one(uint256 x) internal pure returns (uint256[] memory a) {
        a = new uint256[](1);
        a[0] = x;
    }

    function _two(uint256 x, uint256 y) internal pure returns (uint256[] memory a) {
        a = new uint256[](2);
        (a[0], a[1]) = (x, y);
    }

    function test_constructorRejectsBadConfig() public {
        address[] memory quotes = new address[](1);
        quotes[0] = address(proof);
        vm.expectRevert(ProofMarket.InvalidConfig.selector);
        new ProofMarket(IERC20(address(proof)), treasury, FEE_BPS, 0, quotes);
        quotes[0] = address(usdt);
        vm.expectRevert(ProofMarket.InvalidConfig.selector);
        new ProofMarket(IERC20(address(proof)), treasury, 101, 0, quotes);
    }

    function test_sellOrderEscrowsAndPartialFills() public {
        vm.prank(maker);
        uint256 id = market.placeSell(address(usdt), 2 ether, 100 ether, 0); // 100 PROOF at 2 USDT
        assertEq(proof.balanceOf(address(market)), 100 ether);

        vm.prank(taker);
        (uint256 filled, uint256 paid) = market.buy(address(usdt), _one(id), _one(40 ether), type(uint256).max, block.timestamp);
        assertEq(filled, 40 ether);
        assertEq(paid, 80 ether + 0.4 ether);
        assertEq(proof.balanceOf(taker), 1_040 ether);
        assertEq(usdt.balanceOf(maker), 1_000_080 ether);
        assertEq(usdt.balanceOf(treasury), 0.4 ether);
        assertEq(market.getOrder(id).remaining, 60 ether);
        assertTrue(market.isActive(id));

        vm.prank(taker);
        market.buy(address(usdt), _one(id), _one(1_000 ether), type(uint256).max, block.timestamp); // over-ask fills the rest
        assertFalse(market.isActive(id));
        assertEq(proof.balanceOf(address(market)), 0);
    }

    function test_buyOrderEscrowsQuoteAndRefundsRemainder() public {
        vm.prank(maker);
        uint256 id = market.placeBuy(address(usdt), 1.5 ether, 10 ether, 0);
        assertEq(usdt.balanceOf(address(market)), 15 ether);

        vm.prank(taker);
        (uint256 filled, uint256 got) = market.sell(address(usdt), _one(id), _one(4 ether), 0, block.timestamp);
        assertEq(filled, 4 ether);
        assertEq(got, 6 ether - 0.03 ether);
        assertEq(proof.balanceOf(maker), 1_004 ether);
        assertEq(usdt.balanceOf(treasury), 0.03 ether);

        vm.prank(maker);
        market.cancel(id);
        assertEq(usdt.balanceOf(address(market)), 0);
        assertEq(usdt.balanceOf(maker), 1_000_000 ether - 6 ether);
    }

    function test_roundingNeverUnderfundsBuyEscrow() public {
        vm.prank(maker);
        uint256 id = market.placeBuy(address(usdt), 3, 1 ether, 0); // 3 wei of quote per PROOF
        vm.startPrank(taker);
        // Floor rounding hands fills with 0 proceeds back as skipped, so the taker never sells for nothing.
        vm.expectRevert(ProofMarket.NothingFilled.selector);
        market.sell(address(usdt), _one(id), _one(0.2 ether), 0, block.timestamp);
        market.sell(address(usdt), _one(id), _one(0.4 ether), 0, block.timestamp);
        market.sell(address(usdt), _one(id), _one(0.6 ether), 0, block.timestamp);
        vm.stopPrank();
        assertFalse(market.isActive(id));
        assertEq(usdt.balanceOf(address(market)), 0);
    }

    function test_batchSkipsStaleOrdersAndEnforcesSlippage() public {
        vm.prank(maker);
        uint256 a = market.placeSell(address(usdt), 1 ether, 10 ether, 0);
        vm.prank(maker2);
        uint256 b = market.placeSell(address(usdt), 2 ether, 10 ether, 0);
        vm.prank(maker);
        market.cancel(a);

        vm.prank(taker);
        vm.expectRevert(ProofMarket.SlippageExceeded.selector);
        market.buy(address(usdt), _two(a, b), _two(10 ether, 10 ether), 20 ether, block.timestamp);

        vm.prank(taker);
        (uint256 filled,) = market.buy(address(usdt), _two(a, b), _two(10 ether, 10 ether), 21 ether, block.timestamp);
        assertEq(filled, 10 ether); // order a skipped, b filled
    }

    function test_cannotFillOwnOrderOrWrongQuoteOrExpired() public {
        vm.prank(maker);
        uint256 id = market.placeSell(address(usdt), 1 ether, 10 ether, uint64(block.timestamp + 100));
        vm.prank(maker);
        vm.expectRevert(ProofMarket.NothingFilled.selector);
        market.buy(address(usdt), _one(id), _one(1 ether), type(uint256).max, block.timestamp);

        vm.prank(taker);
        vm.expectRevert(ProofMarket.NothingFilled.selector);
        market.buy(address(other), _one(id), _one(1 ether), type(uint256).max, block.timestamp);

        vm.warp(block.timestamp + 100);
        vm.prank(taker);
        vm.expectRevert(ProofMarket.NothingFilled.selector);
        market.buy(address(usdt), _one(id), _one(1 ether), type(uint256).max, block.timestamp);

        market.closeExpired(id); // anyone can tidy, maker gets the refund
        assertEq(proof.balanceOf(maker), 1_000 ether);
    }

    function test_onlyMakerCancels() public {
        vm.prank(maker);
        uint256 id = market.placeSell(address(usdt), 1 ether, 10 ether, 0);
        vm.prank(taker);
        vm.expectRevert(ProofMarket.NotMaker.selector);
        market.cancel(id);
        vm.expectRevert(ProofMarket.NotExpired.selector);
        market.closeExpired(id);
    }

    function test_rejectsUnsupportedQuoteAndDust() public {
        vm.startPrank(maker);
        vm.expectRevert(ProofMarket.UnsupportedQuote.selector);
        market.placeSell(address(other), 1 ether, 10 ether, 0);
        vm.expectRevert(ProofMarket.InvalidOrder.selector);
        market.placeSell(address(usdt), 1 ether, 1e14, 0);
        vm.expectRevert(ProofMarket.InvalidOrder.selector);
        market.placeSell(address(usdt), 0, 10 ether, 0);
        vm.stopPrank();
    }

    function test_activeOrdersPaging() public {
        vm.startPrank(maker);
        for (uint256 i; i < 5; ++i) market.placeSell(address(usdt), uint128(1 ether + i), 1 ether, 0);
        vm.stopPrank();
        (uint256[] memory ids,) = market.activeOrders(3, 10);
        assertEq(ids.length, 2);
        assertEq(market.activeOrderCount(), 5);
    }

    /// Value conservation: every quote unit a taker pays ends up with makers or the treasury.
    function testFuzz_buyConservesValue(uint128 price, uint128 amount, uint128 take) public {
        price = uint128(bound(price, 1, 1e24));
        amount = uint128(bound(amount, 1e15, 500 ether));
        take = uint128(bound(take, 1, amount));
        vm.prank(maker);
        uint256 id = market.placeSell(address(usdt), price, amount, 0);
        uint256 before = usdt.balanceOf(taker);
        vm.prank(taker);
        try market.buy(address(usdt), _one(id), _one(take), type(uint256).max, block.timestamp) returns (uint256 f, uint256 paid) {
            assertEq(before - usdt.balanceOf(taker), paid);
            assertEq(usdt.balanceOf(maker) - 1_000_000 ether + usdt.balanceOf(treasury), paid);
            assertEq(proof.balanceOf(address(market)), amount - f);
        } catch {}
    }
}
