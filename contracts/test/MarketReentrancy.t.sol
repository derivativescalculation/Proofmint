// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {IERC721Receiver} from "@openzeppelin/contracts/token/ERC721/IERC721Receiver.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {LotMarket} from "../src/LotMarket.sol";
import {ProofMarket} from "../src/ProofMarket.sol";
import {MockERC20} from "./mocks/MockERC20.sol";
import {MockERC721} from "./mocks/MockERC721.sol";

/// Buyer contract that re-enters the market from onERC721Received.
contract ReentrantBuyer is IERC721Receiver {
    LotMarket public market;
    uint256 public mode; // 1: buy another listing, 2: cancel a listing, 3: place a bid
    uint256 public target;
    bool public attempted;
    bytes public revertData;

    constructor(LotMarket m, IERC20 usdt) {
        market = m;
        usdt.approve(address(m), type(uint256).max);
    }

    function arm(uint256 mode_, uint256 target_) external {
        mode = mode_;
        target = target_;
    }

    function buy(uint256 id) external {
        market.buyListing(id, type(uint256).max, block.timestamp);
    }

    function onERC721Received(address, address, uint256, bytes calldata) external returns (bytes4) {
        if (mode != 0 && !attempted) {
            attempted = true;
            if (mode == 1) market.buyListing(target, type(uint256).max, block.timestamp);
            else if (mode == 2) market.cancelListing(target);
            else market.placeBid(market.quoteTokens()[0], 1 ether, 1, 0);
        }
        return IERC721Receiver.onERC721Received.selector;
    }
}

/// ERC-20 that calls back into the market on every transfer (only possible if such a token were whitelisted).
contract CallbackToken is ERC20 {
    ProofMarket public market;
    bool public armed;

    constructor() ERC20("Callback", "CB") {}

    function setMarket(ProofMarket m) external {
        market = m;
    }

    function arm() external {
        armed = true;
    }

    function mint(address to, uint256 a) external {
        _mint(to, a);
    }

    function _update(address from, address to, uint256 value) internal override {
        super._update(from, to, value);
        if (armed && address(market) != address(0)) {
            armed = false;
            uint256[] memory ids = new uint256[](1);
            ids[0] = 1;
            market.buy(address(this), ids, ids, type(uint256).max, block.timestamp); // re-entry attempt
        }
    }
}

contract MarketReentrancyTest is Test {
    LotMarket internal lotMarket;
    MockERC721 internal lots;
    MockERC20 internal usdt;
    ReentrantBuyer internal attacker;
    address internal seller = makeAddr("seller");
    address internal treasury = makeAddr("treasury");

    function setUp() public {
        lots = new MockERC721();
        usdt = new MockERC20("Tether", "USDT", 18);
        address[] memory q = new address[](1);
        q[0] = address(usdt);
        lotMarket = new LotMarket(IERC721(address(lots)), treasury, 50, q);
        for (uint256 id = 1; id <= 3; ++id) lots.mint(seller, id);
        vm.startPrank(seller);
        lots.setApprovalForAll(address(lotMarket), true);
        lotMarket.list(1, address(usdt), 10 ether, 0);
        lotMarket.list(2, address(usdt), 10 ether, 0);
        vm.stopPrank();
        attacker = new ReentrantBuyer(lotMarket, IERC20(address(usdt)));
        usdt.mint(address(attacker), 100 ether);
    }

    function _attack(uint256 mode, uint256 target) internal {
        attacker.arm(mode, target);
        vm.expectRevert(); // the nested call hits the reentrancy guard, so the whole purchase reverts
        attacker.buy(1);
        // nothing moved
        assertEq(lots.ownerOf(1), address(lotMarket));
        assertEq(lots.ownerOf(2), address(lotMarket));
        assertEq(usdt.balanceOf(address(attacker)), 100 ether);
        assertEq(usdt.balanceOf(seller), 0);
        (address s1,,,) = lotMarket.listings(1);
        assertEq(s1, seller);
    }

    function test_reentrantBuyDuringLotCallbackReverts() public {
        _attack(1, 2);
    }

    function test_reentrantCancelDuringLotCallbackReverts() public {
        _attack(2, 2);
    }

    function test_reentrantBidDuringLotCallbackReverts() public {
        _attack(3, 0);
    }

    function test_plainContractBuyerStillWorks() public {
        attacker.buy(1);
        assertEq(lots.ownerOf(1), address(attacker));
        assertEq(usdt.balanceOf(seller), 10 ether);
    }

    /// Even a callback token (never whitelisted in deployments) cannot re-enter ProofMarket.
    function test_callbackQuoteTokenCannotReenterProofMarket() public {
        MockERC20 proof = new MockERC20("ProofMint", "PROOF", 18);
        CallbackToken cb = new CallbackToken();
        address[] memory q = new address[](1);
        q[0] = address(cb);
        ProofMarket market = new ProofMarket(IERC20(address(proof)), treasury, 50, 1e15, q);
        cb.setMarket(market);
        proof.mint(seller, 10 ether);
        vm.startPrank(seller);
        proof.approve(address(market), type(uint256).max);
        market.placeSell(address(cb), 1 ether, 5 ether, 0);
        vm.stopPrank();
        address buyer = makeAddr("buyer");
        cb.mint(buyer, 100 ether);
        vm.prank(buyer);
        cb.approve(address(market), type(uint256).max);
        cb.arm();
        uint256[] memory ids = new uint256[](1);
        uint256[] memory amts = new uint256[](1);
        ids[0] = 1;
        amts[0] = 1 ether;
        vm.prank(buyer);
        vm.expectRevert();
        market.buy(address(cb), ids, amts, type(uint256).max, block.timestamp);
        assertEq(proof.balanceOf(address(market)), 5 ether); // escrow untouched
        assertEq(market.getOrder(1).remaining, 5 ether);
    }
}
