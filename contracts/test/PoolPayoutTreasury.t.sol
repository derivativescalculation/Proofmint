// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {PoolPayout, IMiningLotsWithdraw} from "../src/PoolPayout.sol";
import {Treasury} from "../src/Treasury.sol";
import {MockERC20} from "./mocks/MockERC20.sol";

contract PoolPayoutTest is Test {
    PoolPayout internal payout;
    MockERC20 internal proof;
    address internal operator = makeAddr("operator");
    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");

    function setUp() public {
        proof = new MockERC20("ProofMint", "PROOF", 18);
        payout = new PoolPayout(IERC20(address(proof)), operator, 100, IMiningLotsWithdraw(address(0)));
        proof.mint(address(payout), 100 ether); // what ProofMining.claim(epoch, payout) would mint
    }

    function _leaf(address a, uint256 amt) internal pure returns (bytes32) {
        return keccak256(bytes.concat(keccak256(abi.encode(a, amt))));
    }

    function _pair(bytes32 a, bytes32 b) internal pure returns (bytes32) {
        return a < b ? keccak256(abi.encodePacked(a, b)) : keccak256(abi.encodePacked(b, a));
    }

    function test_publishAndClaim() public {
        bytes32 la = _leaf(alice, 70 ether);
        bytes32 lb = _leaf(bob, 29 ether);
        bytes32 root = _pair(la, lb);

        vm.expectRevert(PoolPayout.NotOperator.selector);
        payout.publish(0, root, 99 ether, bytes32(0), "");

        vm.prank(operator);
        vm.expectRevert(PoolPayout.InsufficientUnallocated.selector);
        payout.publish(0, root, 101 ether, bytes32(0), "");

        vm.prank(operator);
        payout.publish(0, root, 99 ether, keccak256("log"), "ipfs://log");
        assertEq(payout.unallocated(), 1 ether);

        bytes32[] memory p = new bytes32[](1);
        p[0] = lb;
        payout.claim(0, alice, 70 ether, p);
        assertEq(proof.balanceOf(alice), 70 ether);

        vm.expectRevert(PoolPayout.AlreadyClaimed.selector);
        payout.claim(0, alice, 70 ether, p);

        p[0] = la;
        vm.expectRevert(PoolPayout.InvalidProof.selector);
        payout.claim(0, bob, 30 ether, p); // wrong amount
        payout.claim(0, bob, 29 ether, p);
        assertEq(payout.outstanding(), 0);
    }

    function test_rootCannotOverspendItsTotal() public {
        bytes32 la = _leaf(alice, 60 ether);
        bytes32 lb = _leaf(bob, 60 ether);
        vm.prank(operator);
        payout.publish(0, _pair(la, lb), 60 ether, bytes32(0), "");
        bytes32[] memory p = new bytes32[](1);
        p[0] = lb;
        payout.claim(0, alice, 60 ether, p);
        p[0] = la;
        vm.expectRevert(PoolPayout.InvalidProof.selector);
        payout.claim(0, bob, 60 ether, p);
    }
}

contract TreasuryTest is Test {
    Treasury internal treasury;
    MockERC20 internal usdt;
    address internal safe = makeAddr("safe");
    address internal vendor = makeAddr("auditor");

    function setUp() public {
        treasury = new Treasury(safe, 2 days);
        usdt = new MockERC20("Tether", "USDT", 18);
        usdt.mint(address(treasury), 1_000 ether); // marketplace fees
    }

    function test_assignProposeDelayExecute() public {
        IERC20 t = IERC20(address(usdt));
        vm.startPrank(safe);
        treasury.assign(Treasury.Reserve.Security, t, 600 ether);
        vm.expectRevert(Treasury.InsufficientReserve.selector);
        treasury.assign(Treasury.Reserve.Operating, t, 500 ether);
        uint256 id = treasury.propose(Treasury.Reserve.Security, t, vendor, 400 ether, "contract audit");
        vm.expectRevert(Treasury.InsufficientReserve.selector);
        treasury.propose(Treasury.Reserve.Security, t, vendor, 300 ether, "overspend");
        vm.stopPrank();

        vm.expectRevert(Treasury.TooEarly.selector);
        treasury.execute(id);
        vm.warp(block.timestamp + 2 days);
        treasury.execute(id);
        assertEq(usdt.balanceOf(vendor), 400 ether);
        vm.expectRevert(Treasury.AlreadyDone.selector);
        treasury.execute(id);
        assertEq(treasury.unassigned(t), 400 ether);
    }

    function test_cancelRestoresReserveAndOnlyOwnerActs() public {
        IERC20 t = IERC20(address(usdt));
        vm.expectRevert(Treasury.NotOwner.selector);
        treasury.assign(Treasury.Reserve.Development, t, 1);
        vm.startPrank(safe);
        treasury.assign(Treasury.Reserve.Development, t, 100 ether);
        uint256 id = treasury.propose(Treasury.Reserve.Development, t, vendor, 100 ether, "x");
        treasury.cancel(id);
        vm.stopPrank();
        assertEq(treasury.reserveBalance(Treasury.Reserve.Development, t), 100 ether);
        vm.warp(block.timestamp + 3 days);
        vm.expectRevert(Treasury.AlreadyDone.selector);
        treasury.execute(id);
    }
}
