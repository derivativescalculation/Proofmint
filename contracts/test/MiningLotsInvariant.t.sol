// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {ProofMining} from "../src/ProofMining.sol";
import {ProofToken} from "../src/ProofToken.sol";
import {MiningLots} from "../src/MiningLots.sol";

/// Random sequences of mining, claims, lot issuance, withdrawals, transfers and redemptions.
contract LotsHandler is Test {
    ProofMining public immutable mining;
    ProofToken public immutable token;
    MiningLots public immutable lots;
    address[] public actors;
    uint256[] public epochsTouched;
    mapping(uint256 => bool) internal touched;

    uint256 public ghostClaimed;
    uint256 public ghostWithdrawn;
    uint256 public ghostIssued;
    uint256 public ghostRedeemed;
    mapping(address => uint256) public issuedBy;
    mapping(address => uint256) public withdrawnBy;
    mapping(uint256 => bool) public redeemedId;
    uint64 internal nonceSeq;

    constructor(ProofMining m) {
        mining = m;
        token = m.token();
        lots = m.lots();
        actors.push(makeAddr("a1"));
        actors.push(makeAddr("a2"));
        actors.push(makeAddr("a3"));
    }

    function actorCount() external view returns (uint256) {
        return actors.length;
    }

    function touchedCount() external view returns (uint256) {
        return epochsTouched.length;
    }

    function submit(uint256 who, bool previous) external {
        mining.openEpoch();
        uint256 e = mining.lastOpenedEpoch();
        if (previous && e > 0) e -= 1;
        ProofMining.EpochState memory s = mining.epochState(e);
        if (s.challenge == bytes32(0) || block.timestamp >= mining.epochEnd(e) + mining.submissionGrace()) return;
        try mining.submit(e, actors[who % 3], 0, ++nonceSeq, 1) {
            if (!touched[e]) {
                touched[e] = true;
                epochsTouched.push(e);
            }
        } catch {}
    }

    function warp(uint256 dt) external {
        vm.warp(block.timestamp + bound(dt, 1, 400));
        vm.roll(block.number + 1);
    }

    function claim(uint256 who, uint256 epochSeed) external {
        if (epochsTouched.length == 0) return;
        try mining.claim(epochsTouched[epochSeed % epochsTouched.length], actors[who % 3]) returns (uint256 amt) {
            ghostClaimed += amt;
        } catch {}
    }

    function issue(uint256 who, uint256 maxLots) external {
        address a = actors[who % 3];
        vm.prank(a);
        try lots.issueLots(bound(maxLots, 1, 30)) returns (uint256, uint256 n) {
            ghostIssued += n;
            issuedBy[a] += n;
        } catch {}
    }

    function withdraw(uint256 who, uint256 amt) external {
        address a = actors[who % 3];
        uint256 p = lots.progress(a);
        if (p == 0) return;
        amt = bound(amt, 1, p);
        vm.prank(a);
        lots.withdraw(amt, a);
        ghostWithdrawn += amt;
        withdrawnBy[a] += amt;
    }

    function transfer(uint256 idSeed, uint256 to) external {
        uint256 next = lots.nextLotId();
        if (next == 1) return;
        uint256 id = 1 + idSeed % (next - 1);
        if (redeemedId[id]) return;
        address owner = lots.ownerOf(id);
        vm.prank(owner);
        lots.transferFrom(owner, actors[to % 3], id);
    }

    function redeem(uint256 idSeed) external {
        uint256 next = lots.nextLotId();
        if (next == 1) return;
        uint256 id = 1 + idSeed % (next - 1);
        if (redeemedId[id]) {
            vm.expectRevert();
            lots.redeem(id); // a second redemption must always fail
            return;
        }
        vm.prank(lots.ownerOf(id));
        lots.redeem(id);
        redeemedId[id] = true;
        ghostRedeemed += 1;
    }
}

contract MiningLotsInvariantTest is Test {
    ProofMining internal mining;
    ProofToken internal token;
    MiningLots internal lots;
    LotsHandler internal handler;
    uint256 internal constant LOT = 0.5 ether;

    function setUp() public {
        vm.warp(1_800_000_000);
        mining = new ProofMining(
            ProofMining.Config({
                epochLength: 300,
                submissionGrace: 60,
                tableSize: 1 << 26,
                initialEpochReward: 50 ether,
                halvingInterval: 5,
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
        handler = new LotsHandler(mining);
        // Baseline through the handler (so its ghosts track it): proofs from all three miners in epoch 0,
        // epoch settled, everyone claims, two miners issue lots. Every random sequence then starts from
        // real entitlement, lots and balances instead of an empty state.
        for (uint256 i; i < 6; ++i) handler.submit(i, false);
        handler.warp(400);
        handler.warp(400);
        for (uint256 i; i < 3; ++i) handler.claim(i, 0);
        handler.issue(0, 30);
        handler.issue(1, 30);
        targetContract(address(handler));
    }

    function _sumProgress() internal view returns (uint256 s) {
        for (uint256 i; i < handler.actorCount(); ++i) s += lots.progress(handler.actors(i));
    }

    function afterInvariant() external view {
        assertGt(handler.touchedCount(), 0, "no mining happened");
        assertGt(lots.totalIssued(), 0, "no lots were issued");
        assertGt(handler.ghostClaimed(), 0, "no entitlement was claimed");
    }

    /// Every lot and every unissued entitlement is backed 1:1 by PROOF held by MiningLots.
    function invariant_fullyBacked() public view {
        assertEq(token.balanceOf(address(lots)), lots.outstanding() * LOT + _sumProgress());
    }

    /// Lots and withdrawals can never exceed verified (claimed) entitlement.
    function invariant_entitlementConserved() public view {
        uint256 credited;
        for (uint256 i; i < handler.actorCount(); ++i) {
            address a = handler.actors(i);
            credited += lots.credited(a);
            assertEq(lots.credited(a), handler.issuedBy(a) * LOT + handler.withdrawnBy(a) + lots.progress(a));
            assertEq(lots.consumed(a), handler.issuedBy(a) * LOT + handler.withdrawnBy(a));
        }
        assertEq(credited, handler.ghostClaimed());
    }

    /// Supply = PROOF circulating + PROOF held by MiningLots; never above the cap; minted only by claims.
    function invariant_supplyAccounting() public view {
        uint256 circulating;
        for (uint256 i; i < handler.actorCount(); ++i) circulating += token.balanceOf(handler.actors(i));
        assertEq(token.totalSupply(), circulating + token.balanceOf(address(lots)));
        assertEq(token.totalSupply(), handler.ghostClaimed());
        assertLe(token.totalSupply(), token.cap());
    }

    /// Lot ids are sequential, never reused, and each is redeemed at most once.
    function invariant_lotCounters() public view {
        assertEq(lots.nextLotId() - 1, lots.totalIssued());
        assertEq(lots.totalIssued(), handler.ghostIssued());
        assertEq(lots.totalRedeemed(), handler.ghostRedeemed());
        assertEq(lots.outstanding(), lots.totalIssued() - lots.totalRedeemed());
        assertEq(lots.totalWithdrawn(), handler.ghostWithdrawn());
    }
}
