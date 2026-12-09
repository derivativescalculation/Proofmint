// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {ProofMining} from "../src/ProofMining.sol";
import {ProofToken} from "../src/ProofToken.sol";
import {Autolykos2} from "../src/lib/Autolykos2.sol";

/// Security review tests for ProofMining (docs/SECURITY_REVIEW.md, questions Q1–Q10).
contract ProofMiningSecurityTest is Test {
    ProofMining internal mining;
    ProofToken internal token;

    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");
    address internal mallory = makeAddr("mallory");

    uint256 internal constant EPOCH = 600;
    uint256 internal constant GRACE = 120;
    uint256 internal constant REWARD = 50 ether;
    uint32 internal constant N = 1 << 26;
    uint256 internal constant TARGET = 4;
    uint256 internal T0;

    function _config() internal view returns (ProofMining.Config memory) {
        return ProofMining.Config({
            epochLength: uint64(EPOCH),
            submissionGrace: uint64(GRACE),
            tableSize: N,
            initialEpochReward: REWARD,
            halvingInterval: 1000,
            minDifficultyFloor: 1,
            targetSubmissions: uint64(TARGET),
                startTime: 0,
                tokenName: "ProofMint",
                tokenSymbol: "PROOF",
                lotSize: 0, feeRecipient: address(0), feeBps: 0, maxSupply: 0, tierHashrate: new uint256[](0), tierReward: new uint256[](0)
        });
    }

    function setUp() public {
        vm.warp(1_800_000_000);
        vm.roll(1000);
        T0 = block.timestamp;
        mining = new ProofMining(_config());
        token = mining.token();
        mining.openEpoch();
    }

    function _mine(ProofMining m, uint256 epoch, address who, uint16 tip, uint256 d, uint64 start) internal view returns (uint64 n) {
        bytes32 header = m.jobHeader(epoch, who, tip, d);
        uint256 target = type(uint256).max / d;
        for (n = start;; ++n) {
            if (Autolykos2.hit(header, n, uint32(epoch), m.tableSize()) < target) return n;
        }
    }

    function _toEpoch(uint256 e) internal {
        vm.warp(T0 + e * EPOCH);
        vm.roll(block.number + 1);
    }

    // ---------------------------------------------------------------- Q1 difficulty manipulation

    /// Every accepted proof is at least the epoch minimum, so the next minimum can never exceed
    /// totalWork / target. Pushing the floor up requires real hashrate.
    function testFuzz_Q1_floorBoundedByRealWork(uint8 subs) public {
        subs = uint8(bound(subs, 0, 14));
        for (uint64 i; i < subs; ++i) mining.submit(0, alice, 0, _mine(mining, 0, alice, 0, 1, i * 10_000), 1);
        ProofMining.EpochState memory s0 = mining.epochState(0);
        _toEpoch(1);
        mining.openEpoch();
        uint256 next = mining.epochState(1).minDifficulty;
        uint256 bound_ = s0.totalWork / TARGET;
        if (bound_ < s0.minDifficulty / 2) bound_ = s0.minDifficulty / 2;
        if (bound_ < 1) bound_ = 1;
        assertLe(next, bound_);
        assertLe(next, s0.minDifficulty * 2);
    }

    function test_Q1_difficultyOutOfRangeRejected() public {
        vm.expectRevert(ProofMining.DifficultyOutOfRange.selector);
        mining.submit(0, alice, 0, 0, 0);
        vm.expectRevert(ProofMining.DifficultyOutOfRange.selector);
        mining.submit(0, alice, 0, 0, (1 << 128) + 1);
    }

    /// Issuance depends only on time: an epoch with 1 unit of work emits the same as one with 1000.
    function test_Q1_issuanceIndependentOfDifficulty() public {
        mining.submit(0, alice, 0, _mine(mining, 0, alice, 0, 1, 0), 1);
        _toEpoch(1);
        mining.openEpoch();
        mining.submit(1, alice, 0, _mine(mining, 1, alice, 0, 64, 0), 64);
        _toEpoch(3);
        assertEq(mining.claim(0, alice), REWARD);
        assertEq(mining.claim(1, alice), REWARD);
    }

    // ---------------------------------------------------------------- Q2 duplicates and replay

    function test_Q2_sameNonceSameDifficultyIsDuplicate() public {
        uint64 n = _mine(mining, 0, alice, 0, 32, 0);
        mining.submit(0, alice, 0, n, 32);
        vm.expectRevert(ProofMining.DuplicateSolution.selector);
        mining.submit(0, alice, 0, n, 32);
    }

    /// C-2 regression: copying a pending proof and resubmitting it at a lower difficulty used to spend its key
    /// and leave the original credited at the floor. The difficulty is now part of the header, so the copy is a
    /// different (almost surely invalid) job and the original still lands with its full difficulty.
    function test_Q2_copyAtLowerDifficultyCannotDowngradeOriginal() public {
        uint256 D = 64;
        uint64 n = _mine(mining, 0, alice, 0, D, 0);
        uint256 low = mining.epochState(0).minDifficulty;
        bytes32 hLow = mining.jobHeader(0, alice, 0, low);
        if (Autolykos2.hit(hLow, n, 0, N) >= type(uint256).max / low) {
            vm.prank(bob);
            vm.expectRevert(ProofMining.InsufficientWork.selector);
            mining.submit(0, alice, 0, n, low);
        } else {
            vm.prank(bob);
            mining.submit(0, alice, 0, n, low); // a genuine, independent proof of the low-difficulty job
        }
        vm.prank(alice);
        mining.submit(0, alice, 0, n, D); // the original is unaffected
        assertGe(mining.workOf(0, alice), D);
    }

    /// C-1 regression: a hit found for difficulty d cannot be re-declared at a higher difficulty, because the
    /// header (and so the hit) changes with the declared difficulty.
    function test_Q1_difficultyCannotBeRaisedAfterHashing() public {
        uint256 d = 16;
        uint64 n = _mine(mining, 0, alice, 0, d, 0);
        uint256 h = Autolykos2.hit(mining.jobHeader(0, alice, 0, d), n, 0, N);
        uint256 claimed = type(uint256).max / (h + 1); // the largest difficulty this hit would have allowed
        if (claimed > (1 << 128)) claimed = 1 << 128;
        assertGt(claimed, d);
        assertGe(Autolykos2.hit(mining.jobHeader(0, alice, 0, claimed), n, 0, N), type(uint256).max / claimed);
        vm.expectRevert(ProofMining.InsufficientWork.selector);
        mining.submit(0, alice, 0, n, claimed);
        mining.submit(0, alice, 0, n, d); // honest declaration works
        assertEq(mining.workOf(0, alice), d);
    }

    /// Same hashing budget, honest vs post-hoc strategy: post-hoc declarations are all rejected, so credited
    /// work tracks real hashes again (the PoC that earned 6.4x before the fix).
    function test_Q1_postHocStrategyEarnsNothingExtra() public {
        uint256 D = 16;
        uint256 tgt = type(uint256).max / D;
        bytes32 ha = mining.jobHeader(0, alice, 0, D);
        bytes32 hm = mining.jobHeader(0, bob, 0, D);
        for (uint64 n; n < 256; ++n) {
            if (Autolykos2.hit(ha, n, 0, N) < tgt) mining.submit(0, alice, 0, n, D);
            uint256 h = Autolykos2.hit(hm, n, 0, N);
            if (h < tgt) {
                uint256 big = type(uint256).max / (h + 1);
                if (big > (1 << 128)) big = 1 << 128;
                if (big > D && Autolykos2.hit(mining.jobHeader(0, bob, 0, big), n, 0, N) >= type(uint256).max / big) {
                    vm.expectRevert(ProofMining.InsufficientWork.selector);
                    mining.submit(0, bob, 0, n, big);
                }
                mining.submit(0, bob, 0, n, D);
            }
        }
        uint256 a = mining.workOf(0, alice);
        uint256 b = mining.workOf(0, bob);
        assertGt(a, 0);
        assertLe(b, a * 2); // same order as honest work: no systematic gain
    }

    function test_Q2_proofNotReplayableOnAnotherDeployment() public {
        ProofMining other = new ProofMining(_config());
        other.openEpoch();
        uint64 n = _mine(mining, 0, alice, 0, 256, 0);
        // The header binds the contract address, so the same nonce is fresh, unrelated work there.
        assertGe(Autolykos2.hit(other.jobHeader(0, alice, 0, 256), n, 0, N), type(uint256).max / 256);
        vm.expectRevert(ProofMining.InsufficientWork.selector);
        other.submit(0, alice, 0, n, 256);
    }

    function test_Q2_proofNotReplayableInAnotherEpoch() public {
        uint64 n = _mine(mining, 0, alice, 0, 256, 0);
        _toEpoch(1);
        mining.openEpoch();
        assertGe(Autolykos2.hit(mining.jobHeader(1, alice, 0, 256), n, 1, N), type(uint256).max / 256);
        vm.expectRevert(ProofMining.InsufficientWork.selector);
        mining.submit(1, alice, 0, n, 256);
    }

    function test_Q2_rejectedDuplicateIsCheap() public {
        uint64 n = _mine(mining, 0, alice, 0, 1, 0);
        mining.submit(0, alice, 0, n, 1);
        uint256 g = gasleft();
        try mining.submit(0, alice, 0, n, 1) {} catch {}
        assertLt(g - gasleft(), 30_000, "duplicate must be rejected before verification");
    }

    // ---------------------------------------------------------------- Q3 double claims

    function test_Q3_claimTwiceAndDuplicateInBatchRevert() public {
        mining.submit(0, alice, 0, _mine(mining, 0, alice, 0, 1, 0), 1);
        _toEpoch(2);
        uint256[] memory eps = new uint256[](2);
        vm.expectRevert(ProofMining.AlreadyClaimed.selector);
        mining.claimMany(eps, alice); // [0, 0]
        assertEq(token.balanceOf(alice), 0);
        mining.claim(0, alice);
        vm.expectRevert(ProofMining.AlreadyClaimed.selector);
        mining.claim(0, alice);
        assertEq(token.balanceOf(alice), REWARD);
    }

    function test_Q3_thirdPartyClaimPaysTheAccount() public {
        mining.submit(0, alice, 0, _mine(mining, 0, alice, 0, 1, 0), 1);
        _toEpoch(2);
        vm.prank(mallory);
        mining.claim(0, alice);
        assertEq(token.balanceOf(alice), REWARD);
        assertEq(token.balanceOf(mallory), 0);
    }

    // ---------------------------------------------------------------- Q4 epoch accounting

    function test_Q4_cannotSubmitToFutureOrUnopenedEpoch() public {
        vm.expectRevert(ProofMining.EpochNotOpen.selector);
        mining.submit(1, alice, 0, 0, 1);
        _toEpoch(3);
        mining.openEpoch();
        vm.expectRevert(ProofMining.EpochNotOpen.selector);
        mining.submit(2, alice, 0, 0, 1); // skipped
    }

    function test_Q4_graceProofsCountTowardTheirOwnEpoch() public {
        uint64 n = _mine(mining, 0, alice, 0, 2, 0);
        _toEpoch(1);
        mining.openEpoch();
        mining.submit(0, alice, 0, n, 2);
        assertEq(mining.epochState(0).totalWork, 2);
        assertEq(mining.epochState(1).totalWork, 0);
    }

    // ---------------------------------------------------------------- Q5 proofs for another wallet

    /// forge-config: default.fuzz.runs = 32
    function testFuzz_Q5_proofCannotBeRedirected(address thief) public {
        vm.assume(thief != alice && thief != address(0));
        uint64 n = _mine(mining, 0, alice, 0, 256, 0);
        bytes32 h = mining.jobHeader(0, thief, 0, 256);
        vm.assume(Autolykos2.hit(h, n, 0, N) >= type(uint256).max / 256);
        vm.prank(thief);
        vm.expectRevert(ProofMining.InsufficientWork.selector);
        mining.submit(0, thief, 0, n, 256);
    }

    // ---------------------------------------------------------------- Q6 epoch boundaries

    function test_Q6_exactBoundaries() public {
        uint64 a = _mine(mining, 0, alice, 0, 1, 0);
        uint64 b = _mine(mining, 0, alice, 0, 1, a + 1);
        vm.warp(T0 + EPOCH + GRACE - 1); // last second of epoch 0's window
        mining.submit(0, alice, 0, a, 1);
        vm.expectRevert(ProofMining.EpochNotFinal.selector);
        mining.claim(0, alice);
        vm.warp(T0 + EPOCH + GRACE); // window closed, claims open
        vm.expectRevert(ProofMining.SubmissionWindowClosed.selector);
        mining.submit(0, alice, 0, b, 1);
        assertEq(mining.claim(0, alice), REWARD);
    }

    /// FINDING F-1 (fixed): the next challenge must not be computable from state that exists before
    /// the epoch opens. Otherwise the last submitter of the previous epoch could mine the next epoch
    /// early. Opening the same epoch from identical contract state on top of two different parent
    /// blocks must give different challenges.
    function test_Q6_nextChallengeUnpredictableBeforeOpening() public {
        mining.submit(0, alice, 0, _mine(mining, 0, alice, 0, 1, 0), 1);
        bytes32 stateOnly = keccak256(abi.encode(mining.epochState(0).challenge, mining.entropy(), uint256(1)));
        _toEpoch(1);
        uint256 snap = vm.snapshotState();
        vm.setBlockhash(block.number - 1, keccak256("parent A"));
        mining.openEpoch();
        bytes32 a = mining.epochState(1).challenge;
        vm.revertToState(snap);
        vm.setBlockhash(block.number - 1, keccak256("parent B"));
        mining.openEpoch();
        bytes32 b = mining.epochState(1).challenge;
        assertTrue(a != b, "challenge independent of the opening block");
        assertTrue(a != stateOnly && b != stateOnly, "challenge computable from prior state");
        assertEq(b, keccak256(abi.encode(mining.epochState(0).challenge, mining.entropy(), uint256(1), keccak256("parent B"))));
    }

    /// Fair launch: nothing can be mined or opened before the announced start time, and the first
    /// challenge depends on the block that opens it, so the deployer cannot premine epoch 0.
    function test_Q6_fairLaunchStartTime() public {
        ProofMining.Config memory c = _config();
        c.startTime = uint64(block.timestamp + 1 days);
        ProofMining later = new ProofMining(c);
        assertEq(later.genesis(), c.startTime);
        vm.expectRevert(ProofMining.NotStarted.selector);
        later.openEpoch();
        vm.expectRevert(ProofMining.NotStarted.selector);
        later.submit(0, alice, 0, 0, 1);
        vm.expectRevert(ProofMining.EpochNotOpen.selector);
        later.jobHeader(0, alice, 0, 1);

        vm.warp(c.startTime);
        vm.roll(block.number + 5);
        vm.setBlockhash(block.number - 1, keccak256("launch block parent"));
        later.openEpoch();
        assertTrue(later.started());
        assertEq(later.currentEpoch(), 0);
        bytes32 seed = keccak256(abi.encode(later.JOB_TAG(), block.chainid, address(later)));
        assertEq(later.epochState(0).challenge, keccak256(abi.encode(seed, bytes32(0), uint256(0), keccak256("launch block parent"))));

        c.startTime = uint64(block.timestamp - 1);
        vm.expectRevert(ProofMining.InvalidConfig.selector);
        new ProofMining(c);
    }

    /// A network that starts late opens the current epoch; earlier epochs are never mined or minted.
    function test_Q6_lateFirstOpenSkipsEarlierEpochs() public {
        ProofMining.Config memory c = _config();
        c.startTime = uint64(block.timestamp + 10);
        ProofMining later = new ProofMining(c);
        vm.warp(c.startTime + 3 * EPOCH + 5);
        later.openEpoch();
        assertEq(later.lastOpenedEpoch(), 3);
        vm.expectRevert(ProofMining.EpochNotOpen.selector);
        later.submit(0, alice, 0, 0, 1);
    }

    function test_Q10_epochAboveSpecRangeRejected() public {
        vm.expectRevert(ProofMining.EpochOutOfRange.selector);
        mining.submit(uint256(1) << 31, alice, 0, 0, 1);
    }

    // ---------------------------------------------------------------- Q7 supply limit

    function testFuzz_Q7_claimsNeverExceedEpochReward(uint8 a, uint8 b, uint8 c) public {
        uint256[3] memory ds = [uint256(bound(a, 1, 40)), uint256(bound(b, 1, 40)), uint256(bound(c, 1, 40))];
        address[3] memory who = [alice, bob, mallory];
        for (uint256 i; i < 3; ++i) mining.submit(0, who[i], 0, _mine(mining, 0, who[i], 0, ds[i], 0), ds[i]);
        _toEpoch(2);
        uint256 total;
        for (uint256 i; i < 3; ++i) total += mining.claim(0, who[i]);
        assertLe(total, REWARD);
        assertGe(total, REWARD - 3); // rounding dust only
        assertLe(token.totalSupply(), token.cap());
    }

    function test_Q7_capCoversWholeSchedule() public view {
        uint256 total;
        for (uint256 k; k < 256; ++k) total += (REWARD >> k) * 1000;
        assertLe(total, token.cap());
    }

    // ---------------------------------------------------------------- Q8 resource consumption

    function test_Q8_invalidProofCostIsBoundedAndPaidBySubmitter() public {
        uint256 g = gasleft();
        try mining.submit(0, alice, 0, 1, 1 << 128) {} catch {}
        uint256 used = g - gasleft();
        assertLt(used, 1_200_000);
        assertEq(mining.proofCount(), 0);
    }

    // ---------------------------------------------------------------- Q9 parameters

    function test_Q9_parametersArePublicAndImmutable() public view {
        ProofMining.Config memory c = _config();
        assertEq(mining.epochLength(), c.epochLength);
        assertEq(mining.submissionGrace(), c.submissionGrace);
        assertEq(mining.tableSize(), c.tableSize);
        assertEq(mining.initialEpochReward(), c.initialEpochReward);
        assertEq(mining.halvingInterval(), c.halvingInterval);
        assertEq(mining.minDifficultyFloor(), c.minDifficultyFloor);
        assertEq(mining.targetSubmissions(), c.targetSubmissions);
        assertEq(token.minter(), address(mining));
    }

    /// Test deployments get a distinct token identity, including the EIP-712 permit domain.
    function test_Q9_tokenIdentityIsConfigurable() public {
        assertEq(token.name(), "ProofMint");
        assertEq(token.symbol(), "PROOF");
        ProofMining.Config memory c = _config();
        c.tokenName = "ProofMint Test";
        c.tokenSymbol = "tPROOF";
        ProofToken t = new ProofMining(c).token();
        assertEq(t.name(), "ProofMint Test");
        assertEq(t.symbol(), "tPROOF");
        (, string memory domainName,,,,,) = t.eip712Domain();
        assertEq(domainName, "ProofMint Test");
        assertTrue(t.DOMAIN_SEPARATOR() != token.DOMAIN_SEPARATOR());
    }

    function test_Q9_emptyTokenIdentityRejected() public {
        ProofMining.Config memory c = _config();
        c.tokenName = "";
        vm.expectRevert(ProofMining.InvalidConfig.selector);
        new ProofMining(c);
        c = _config();
        c.tokenSymbol = "";
        vm.expectRevert(ProofMining.InvalidConfig.selector);
        new ProofMining(c);
    }

    /// FINDING F-3: Autolykos v2 defines N and h as 31-bit (Java Int) values; larger inputs are
    /// outside the specification and its test coverage, so deployment must reject them.
    function test_Q10_tableSizeOutsideSpecRejected() public {
        ProofMining.Config memory c = _config();
        c.tableSize = uint32(1 << 31);
        vm.expectRevert(ProofMining.InvalidConfig.selector);
        new ProofMining(c);
        c.tableSize = 1 << 10; // far too small to be memory-hard
        vm.expectRevert(ProofMining.InvalidConfig.selector);
        new ProofMining(c);
    }
}
