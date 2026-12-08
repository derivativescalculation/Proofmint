// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {ProofMarket} from "../src/ProofMarket.sol";
import {LotMarket} from "../src/LotMarket.sol";
import {Treasury} from "../src/Treasury.sol";
import {MockERC20} from "./mocks/MockERC20.sol";
import {MockERC721} from "./mocks/MockERC721.sol";

// ============================================================================== ProofMarket

contract ProofMarketHandler is Test {
    ProofMarket public market;
    MockERC20 public proof;
    MockERC20 public usdt;
    address public treasury;
    address[] public actors;

    constructor(ProofMarket m, MockERC20 p, MockERC20 u, address t) {
        market = m;
        proof = p;
        usdt = u;
        treasury = t;
        for (uint256 i; i < 3; ++i) {
            address a = makeAddr(string(abi.encodePacked("trader", i)));
            actors.push(a);
            p.mint(a, 1_000_000 ether);
            u.mint(a, 1_000_000 ether);
            vm.startPrank(a);
            p.approve(address(m), type(uint256).max);
            u.approve(address(m), type(uint256).max);
            vm.stopPrank();
        }
    }

    function actorCount() external view returns (uint256) {
        return actors.length;
    }

    function _who(uint256 s) internal view returns (address) {
        return actors[s % actors.length];
    }

    function _activeId(uint256 seed) internal view returns (uint256 id, bool ok) {
        uint256 n = market.activeOrderCount();
        if (n == 0) return (0, false);
        (uint256[] memory ids,) = market.activeOrders(seed % n, 1);
        return (ids[0], true);
    }

    function placeSell(uint256 who, uint128 price, uint128 amount, bool expiring) external {
        price = uint128(bound(price, 1, 1e21));
        amount = uint128(bound(amount, 1e15, 1_000 ether));
        vm.prank(_who(who));
        market.placeSell(address(usdt), price, amount, expiring ? uint64(block.timestamp + 300) : 0);
    }

    function placeBuy(uint256 who, uint128 price, uint128 amount, bool expiring) external {
        price = uint128(bound(price, 1, 1e21));
        amount = uint128(bound(amount, 1e15, 1_000 ether));
        vm.prank(_who(who));
        market.placeBuy(address(usdt), price, amount, expiring ? uint64(block.timestamp + 300) : 0);
    }

    function cancel(uint256 seed) external {
        (uint256 id, bool ok) = _activeId(seed);
        if (!ok) return;
        vm.prank(market.getOrder(id).maker);
        market.cancel(id);
    }

    function closeExpired(uint256 seed) external {
        (uint256 id, bool ok) = _activeId(seed);
        if (!ok) return;
        ProofMarket.Order memory o = market.getOrder(id);
        if (o.expiry == 0 || block.timestamp < o.expiry) return;
        market.closeExpired(id);
    }

    function take(uint256 who, uint256 seed, uint256 amt) external {
        (uint256 id, bool ok) = _activeId(seed);
        if (!ok) return;
        ProofMarket.Order memory o = market.getOrder(id);
        address taker = _who(who);
        if (taker == o.maker) taker = _who(who + 1);
        uint256[] memory ids = new uint256[](1);
        uint256[] memory amts = new uint256[](1);
        ids[0] = id;
        amts[0] = bound(amt, 1, o.remaining);
        vm.prank(taker);
        if (o.side == ProofMarket.Side.Sell) {
            try market.buy(address(usdt), ids, amts, type(uint256).max, block.timestamp) {} catch {}
        } else {
            try market.sell(address(usdt), ids, amts, 0, block.timestamp) {} catch {}
        }
    }

    function warp(uint256 dt) external {
        vm.warp(block.timestamp + bound(dt, 1, 200));
    }
}

contract ProofMarketInvariantTest is Test {
    ProofMarket internal market;
    MockERC20 internal proof;
    MockERC20 internal usdt;
    ProofMarketHandler internal h;
    address internal treasury = makeAddr("treasury");
    uint256 internal constant MINTED = 3_000_000 ether;

    function setUp() public {
        proof = new MockERC20("ProofMint", "PROOF", 18);
        usdt = new MockERC20("Tether", "USDT", 18);
        address[] memory q = new address[](1);
        q[0] = address(usdt);
        market = new ProofMarket(IERC20(address(proof)), treasury, 50, 1e15, q);
        h = new ProofMarketHandler(market, proof, usdt, treasury);
        // Baseline through the handler: open orders on both sides and partial fills, so every run starts
        // with escrow, trades and fees.
        h.placeSell(0, 2 ether, 10 ether, false);
        h.placeBuy(1, 1 ether, 5 ether, false);
        h.placeSell(2, 3 ether, 7 ether, true);
        h.take(1, 0, 4 ether);
        h.take(0, 1, 2 ether);
        targetContract(address(h));
    }

    function afterInvariant() external view {
        assertGt(market.nextOrderId(), 3, "no orders were placed");
        assertGt(usdt.balanceOf(treasury), 0, "no trade paid a fee");
    }

    function _escrow() internal view returns (uint256 proofEscrow, uint256 quoteEscrow) {
        (, ProofMarket.Order[] memory os) = market.activeOrders(0, 10_000);
        for (uint256 i; i < os.length; ++i) {
            if (os[i].side == ProofMarket.Side.Sell) proofEscrow += os[i].remaining;
            else quoteEscrow += os[i].escrowQuote;
        }
    }

    /// The market holds exactly what open orders escrow: nothing more, nothing less.
    function invariant_escrowEqualsOpenOrders() public view {
        (uint256 p, uint256 q) = _escrow();
        assertEq(proof.balanceOf(address(market)), p);
        assertEq(usdt.balanceOf(address(market)), q);
    }

    /// Tokens are never created or destroyed: traders + market + treasury always sum to what was minted.
    function invariant_conservation() public view {
        uint256 p = proof.balanceOf(address(market)) + proof.balanceOf(treasury);
        uint256 q = usdt.balanceOf(address(market)) + usdt.balanceOf(treasury);
        for (uint256 i; i < h.actorCount(); ++i) {
            p += proof.balanceOf(h.actors(i));
            q += usdt.balanceOf(h.actors(i));
        }
        assertEq(p, MINTED);
        assertEq(q, MINTED);
    }

    /// Every buy escrow covers its remaining amount at its price (rounding never underfunds).
    function invariant_buyEscrowCoversRemaining() public view {
        (, ProofMarket.Order[] memory os) = market.activeOrders(0, 10_000);
        for (uint256 i; i < os.length; ++i) {
            if (os[i].side == ProofMarket.Side.Buy) {
                assertGe(uint256(os[i].escrowQuote), uint256(os[i].remaining) * os[i].price / 1e18);
            }
        }
    }
}

// ============================================================================== LotMarket

contract LotMarketHandler is Test {
    LotMarket public market;
    MockERC721 public lots;
    MockERC20 public usdt;
    address[] public actors;
    uint256 public constant LOTS = 30;
    uint256[] public bidIds;

    constructor(LotMarket m, MockERC721 l, MockERC20 u) {
        market = m;
        lots = l;
        usdt = u;
        for (uint256 i; i < 3; ++i) {
            address a = makeAddr(string(abi.encodePacked("lotter", i)));
            actors.push(a);
            u.mint(a, 1_000_000 ether);
            vm.startPrank(a);
            u.approve(address(m), type(uint256).max);
            l.setApprovalForAll(address(m), true);
            vm.stopPrank();
        }
        for (uint256 id = 1; id <= LOTS; ++id) l.mint(actors[id % 3], id);
    }

    function actorCount() external view returns (uint256) {
        return actors.length;
    }

    function bidCount() external view returns (uint256) {
        return bidIds.length;
    }

    function list(uint256 idSeed, uint128 price) external {
        uint256 id = 1 + idSeed % LOTS;
        address owner = lots.ownerOf(id);
        if (owner == address(market)) return;
        vm.prank(owner);
        market.list(id, address(usdt), uint128(bound(price, 1, 1e21)), 0);
    }

    function cancelListing(uint256 idSeed) external {
        uint256 id = 1 + idSeed % LOTS;
        (address seller,,,) = market.listings(id);
        if (seller == address(0)) return;
        vm.prank(seller);
        market.cancelListing(id);
    }

    function buy(uint256 who, uint256 idSeed) external {
        uint256 id = 1 + idSeed % LOTS;
        (address seller,,,) = market.listings(id);
        if (seller == address(0)) return;
        address buyer = actors[who % 3];
        if (buyer == seller) buyer = actors[(who + 1) % 3];
        vm.prank(buyer);
        market.buyListing(id, type(uint256).max, block.timestamp);
    }

    function bid(uint256 who, uint128 price, uint64 qty) external {
        vm.prank(actors[who % 3]);
        bidIds.push(market.placeBid(address(usdt), uint128(bound(price, 1, 1e21)), uint64(bound(qty, 1, 5)), 0));
    }

    function cancelBid(uint256 seed) external {
        if (bidIds.length == 0) return;
        uint256 id = bidIds[seed % bidIds.length];
        (address bidder,,, uint64 remaining,) = market.bids(id);
        if (remaining == 0) return;
        vm.prank(bidder);
        market.cancelBid(id);
    }

    function sellToBid(uint256 seed, uint256 idSeed) external {
        if (bidIds.length == 0) return;
        uint256 bidId = bidIds[seed % bidIds.length];
        (address bidder,,, uint64 remaining,) = market.bids(bidId);
        if (remaining == 0) return;
        uint256 id = 1 + idSeed % LOTS;
        address owner = lots.ownerOf(id);
        if (owner == address(market) || owner == bidder) return;
        uint256[] memory ids = new uint256[](1);
        ids[0] = id;
        vm.prank(owner);
        market.sellToBid(bidId, ids, 0, block.timestamp);
    }
}

contract LotMarketInvariantTest is Test {
    LotMarket internal market;
    MockERC721 internal lots;
    MockERC20 internal usdt;
    LotMarketHandler internal h;
    address internal treasury = makeAddr("treasury");

    function setUp() public {
        lots = new MockERC721();
        usdt = new MockERC20("Tether", "USDT", 18);
        address[] memory q = new address[](1);
        q[0] = address(usdt);
        market = new LotMarket(IERC721(address(lots)), treasury, 50, q);
        h = new LotMarketHandler(market, lots, usdt);
        h.list(1, 5 ether);
        h.list(2, 6 ether);
        h.buy(0, 1);
        h.bid(0, 4 ether, 3);
        h.sellToBid(0, 4);
        targetContract(address(h));
    }

    function afterInvariant() external view {
        assertGt(h.bidCount(), 0, "no bids");
        assertGt(usdt.balanceOf(treasury), 0, "no lot trade paid a fee");
    }

    /// A lot is held by the market if and only if it has an active listing.
    function invariant_escrowedLotsAreExactlyListed() public view {
        for (uint256 id = 1; id <= h.LOTS(); ++id) {
            (address seller,,,) = market.listings(id);
            assertEq(lots.ownerOf(id) == address(market), seller != address(0));
        }
    }

    /// Quote tokens held equal open bid escrow (price x remaining over all bids).
    function invariant_bidEscrowConserved() public view {
        uint256 owed;
        for (uint256 i; i < h.bidCount(); ++i) {
            (,, uint128 price, uint64 remaining,) = market.bids(h.bidIds(i));
            owed += uint256(price) * remaining;
        }
        assertEq(usdt.balanceOf(address(market)), owed);
    }

    function invariant_quoteConservation() public view {
        uint256 total = usdt.balanceOf(address(market)) + usdt.balanceOf(treasury);
        for (uint256 i; i < h.actorCount(); ++i) total += usdt.balanceOf(h.actors(i));
        assertEq(total, 3_000_000 ether);
    }
}

// ============================================================================== Treasury

contract TreasuryHandler is Test {
    Treasury public treasury;
    MockERC20 public usdt;
    address public owner;
    uint256 public deposited;
    uint256 public paidOut;
    uint256 public proposals;

    constructor(Treasury t, MockERC20 u, address o) {
        treasury = t;
        usdt = u;
        owner = o;
    }

    function deposit(uint256 amt) external {
        amt = bound(amt, 1, 1e24);
        usdt.mint(address(treasury), amt);
        deposited += amt;
    }

    function assign(uint8 reserve, uint256 amt) external {
        uint256 free = treasury.unassigned(IERC20(address(usdt)));
        if (free == 0) return;
        vm.prank(owner);
        treasury.assign(Treasury.Reserve(reserve % 4), IERC20(address(usdt)), bound(amt, 1, free));
    }

    function reassign(uint8 from, uint8 to, uint256 amt) external {
        uint256 bal = treasury.reserveBalance(Treasury.Reserve(from % 4), IERC20(address(usdt)));
        if (bal == 0) return;
        vm.prank(owner);
        treasury.reassign(Treasury.Reserve(from % 4), Treasury.Reserve(to % 4), IERC20(address(usdt)), bound(amt, 1, bal));
    }

    function propose(uint8 reserve, uint256 amt) external {
        uint256 bal = treasury.reserveBalance(Treasury.Reserve(reserve % 4), IERC20(address(usdt)));
        if (bal == 0) return;
        vm.prank(owner);
        treasury.propose(Treasury.Reserve(reserve % 4), IERC20(address(usdt)), makeAddr("vendor"), bound(amt, 1, bal), "x");
        proposals++;
    }

    function cancel(uint256 seed) external {
        if (proposals == 0) return;
        uint256 id = seed % proposals;
        if (treasury.getProposal(id).done) return;
        vm.prank(owner);
        treasury.cancel(id);
    }

    function execute(uint256 seed) external {
        if (proposals == 0) return;
        uint256 id = seed % proposals;
        Treasury.Proposal memory p = treasury.getProposal(id);
        if (p.done || block.timestamp < p.executableAt) return;
        treasury.execute(id);
        paidOut += p.amount;
    }

    function warp(uint256 dt) external {
        vm.warp(block.timestamp + bound(dt, 1, 1 days));
    }
}

contract TreasuryInvariantTest is Test {
    Treasury internal treasury;
    MockERC20 internal usdt;
    TreasuryHandler internal h;
    address internal owner = makeAddr("safe");

    function setUp() public {
        treasury = new Treasury(owner, 2 days);
        usdt = new MockERC20("Tether", "USDT", 18);
        h = new TreasuryHandler(treasury, usdt, owner);
        h.deposit(1_000 ether);
        h.assign(0, 600 ether);
        h.propose(0, 200 ether);
        targetContract(address(h));
    }

    function afterInvariant() external view {
        assertGt(h.deposited(), 0);
        assertGt(treasury.proposalCount(), 0, "no proposals");
    }

    /// Reserves plus pending (not executed, not cancelled) proposals equal the assigned total,
    /// which never exceeds the balance; nothing leaves except executed, matured proposals.
    function invariant_reserveAccounting() public view {
        IERC20 t = IERC20(address(usdt));
        uint256 reserves;
        for (uint8 r; r < 4; ++r) reserves += treasury.reserveBalance(Treasury.Reserve(r), t);
        uint256 pending;
        for (uint256 i; i < treasury.proposalCount(); ++i) {
            Treasury.Proposal memory p = treasury.getProposal(i);
            if (!p.done) pending += p.amount;
        }
        assertEq(reserves + pending, treasury.assignedTotal(t));
        assertLe(treasury.assignedTotal(t), usdt.balanceOf(address(treasury)));
        assertEq(usdt.balanceOf(address(treasury)), h.deposited() - h.paidOut());
    }
}
