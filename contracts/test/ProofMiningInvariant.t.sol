// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {ProofMining} from "../src/ProofMining.sol";
import {ProofToken} from "../src/ProofToken.sol";

/// Drives ProofMining with random submissions (including grace-window ones), time jumps and claims.
contract MiningHandler is Test {
    ProofMining public immutable mining;
    address[] public actors;
    uint256[] public touched;
    mapping(uint256 => bool) public isTouched;
    mapping(uint256 => uint256) public claimedIn;
    mapping(uint256 => mapping(address => uint256)) public claimedBy;
    uint256 public proofs;
    uint256 public claimedTotal;

    constructor(ProofMining m) {
        mining = m;
        actors.push(makeAddr("a1"));
        actors.push(makeAddr("a2"));
        actors.push(makeAddr("a3"));
        actors.push(address(this)); // receives relayer tips
    }

    function actorCount() external view returns (uint256) {
        return actors.length;
    }

    function touchedCount() external view returns (uint256) {
        return touched.length;
    }

    function submit(uint256 actorSeed, uint16 tip, uint64 nonce, bool previous) external {
        mining.openEpoch();
        uint256 e = mining.lastOpenedEpoch();
        if (previous && e > 0) e -= 1;
        ProofMining.EpochState memory s = mining.epochState(e);
        if (s.challenge == bytes32(0) || block.timestamp >= mining.epochEnd(e) + mining.submissionGrace()) return;
        address who = actors[actorSeed % 3];
        tip = uint16(bound(tip, 0, 10_000));
        // minDifficultyFloor is 1 in this suite, so any nonce is valid at the floor.
        try mining.submit(e, who, tip, nonce, s.minDifficulty == 1 ? 1 : 0) {
            proofs++;
            if (!isTouched[e]) {
                isTouched[e] = true;
                touched.push(e);
            }
        } catch {}
    }

    function warp(uint256 dt) external {
        vm.warp(block.timestamp + bound(dt, 1, 500));
        vm.roll(block.number + 1);
    }

    function claim(uint256 actorSeed, uint256 epochSeed) external {
        if (touched.length == 0) return;
        uint256 e = touched[epochSeed % touched.length];
        address who = actors[actorSeed % actors.length];
        try mining.claim(e, who) returns (uint256 amt) {
            claimedIn[e] += amt;
            claimedBy[e][who] += amt;
            claimedTotal += amt;
        } catch {}
    }
}

contract ProofMiningInvariantTest is Test {
    ProofMining internal mining;
    ProofToken internal token;
    MiningHandler internal handler;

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
                lotSize: 0, feeRecipient: address(0), feeBps: 0, maxSupply: 0, tierHashrate: new uint256[](0), tierReward: new uint256[](0)
            })
        );
        token = mining.token();
        handler = new MiningHandler(mining);
        targetContract(address(handler));
    }

    /// Guards against a vacuous pass: the random sequences must actually mine and claim.
    function afterInvariant() external view {
        assertGt(handler.proofs(), 0, "no proofs were submitted");
        assertGt(handler.touchedCount(), 0);
    }

    function invariant_supplyWithinCap() public view {
        assertLe(token.totalSupply(), token.cap());
    }

    function invariant_supplyEqualsClaims() public view {
        assertEq(token.totalSupply(), handler.claimedTotal());
    }

    function invariant_epochClaimsWithinEpochReward() public view {
        for (uint256 i; i < handler.touchedCount(); ++i) {
            uint256 e = handler.touched(i);
            assertLe(handler.claimedIn(e), mining.epochReward(e));
        }
    }

    function invariant_totalWorkEqualsSumOfAccounts() public view {
        for (uint256 i; i < handler.touchedCount(); ++i) {
            uint256 e = handler.touched(i);
            uint256 sum;
            for (uint256 a; a < handler.actorCount(); ++a) sum += mining.workOf(e, handler.actors(a));
            assertEq(sum, mining.epochState(e).totalWork);
        }
    }

    function invariant_claimsMatchProRataShare() public view {
        for (uint256 i; i < handler.touchedCount(); ++i) {
            uint256 e = handler.touched(i);
            uint256 total = mining.epochState(e).totalWork;
            for (uint256 a; a < handler.actorCount(); ++a) {
                address who = handler.actors(a);
                if (mining.claimed(e, who)) {
                    assertEq(handler.claimedBy(e, who), mining.epochReward(e) * mining.workOf(e, who) / total);
                }
            }
        }
    }

    function invariant_proofCountMatches() public view {
        assertEq(mining.proofCount(), handler.proofs());
    }
}
