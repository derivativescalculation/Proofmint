// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {ProofToken} from "./ProofToken.sol";
import {MiningLots} from "./MiningLots.sol";
import {Autolykos2} from "./lib/Autolykos2.sol";

/// @title ProofMining
/// @notice Issues $PROOF to GPU miners for Autolykos v2 proof-of-work that is verified on-chain.
///
/// Mining model (see spec/PROTOCOL.md):
///  - Time is divided into fixed-length epochs (by block.timestamp, not block number, because BSC
///    block times change across hard forks). Each epoch emits a fixed reward set by the schedule.
///  - Mining starts at an announced `startTime`. Each epoch has a challenge that mixes in the parent
///    block hash at the moment the epoch opens, so nobody can compute it in advance. A miner searches
///    for a nonce whose Autolykos v2 hit over the job header is below 2^256 / d. The miner picks
///    the difficulty d, as long as d >= the epoch's minimum. A valid solution credits d units of work.
///  - When the epoch closes, its reward is split pro rata to credited work. Every hash has the same
///    expected reward whatever d the miner picks, so large miners submit rarely and small miners
///    can submit often enough to keep variance low.
///  - The job header binds chain id, this contract, epoch, challenge, beneficiary and relayer tip.
///    Anyone (including a relayer without the miner's key) can submit a solution, but it can
///    only ever credit the beneficiary it was mined for.
contract ProofMining {
    struct Config {
        uint64 epochLength; // seconds per epoch
        uint64 submissionGrace; // seconds after an epoch ends during which its solutions are still accepted
        uint32 tableSize; // Autolykos table size N
        uint256 initialEpochReward; // $PROOF (18 decimals) emitted per epoch before the first halving
        uint64 halvingInterval; // epochs between reward halvings
        uint256 minDifficultyFloor; // lowest allowed per-solution difficulty
        uint64 targetSubmissions; // solutions per epoch the minimum difficulty steers toward
        uint64 startTime; // unix time mining starts (0 = at deployment); epoch 0 begins here
        string tokenName; // "ProofMint" for $PROOF; test deployments use a distinct name
        string tokenSymbol; // "PROOF" for $PROOF; test deployments use a distinct symbol
        uint256 lotSize; // 0 = claims mint PROOF to the account; > 0 = claims credit MiningLots (lots of this size)
        address feeRecipient; // receives the mining fee as PROOF (required when feeBps > 0)
        uint16 feeBps; // share of every claimed reward minted to feeRecipient (at most MAX_FEE_BPS)
        uint256 maxSupply; // token cap; 0 = 2 * initialEpochReward * halvingInterval (the halving schedule's bound)
        uint256[] tierHashrate; // participation tiers: ascending network hashrate thresholds (hashes per second)
        uint256[] tierReward; // epoch reward when the previous epoch's hashrate reached the matching threshold
    }

    struct EpochState {
        bytes32 challenge;
        uint256 minDifficulty;
        uint256 totalWork;
        uint64 submissions;
        uint256 reward; // emission assigned to this epoch when it opened (participation tier, trimmed to the cap)
    }

    /// @dev v2 job format: the header commits to the difficulty, so a solution is valid for exactly one
    ///      difficulty, chosen before hashing. (v1 headers left it out; see AUDIT_REPORT_2026-12-09 C-1/C-2.)
    bytes32 public constant JOB_TAG = keccak256("ProofMint.v2.job");
    uint256 public constant MAX_DIFFICULTY = 1 << 128;
    uint256 public constant MAX_TIP_BPS = 10_000;
    /// @dev Autolykos v2 defines the table size N and the height h as 31-bit (Java Int) values.
    uint256 public constant MAX_TABLE_SIZE = (1 << 31) - 1;
    uint256 public constant MIN_TABLE_SIZE = 1 << 16;
    uint256 public constant MAX_EPOCH = (1 << 31) - 1;
    uint256 public constant MAX_FEE_BPS = 1_000; // hard ceiling: 10%
    uint256 public constant MAX_TIERS = 8;

    ProofToken public immutable token;
    /// @notice Mining-lot receipts, or address(0) when lots are disabled (`lotSize == 0`).
    MiningLots public immutable lots;
    uint256 public immutable genesis;
    uint256 public immutable epochLength;
    uint256 public immutable submissionGrace;
    uint32 public immutable tableSize;
    uint256 public immutable initialEpochReward;
    uint256 public immutable halvingInterval;
    uint256 public immutable minDifficultyFloor;
    uint256 public immutable targetSubmissions;
    address public immutable feeRecipient;
    uint256 public immutable feeBps;
    uint256 public immutable maxSupply;

    mapping(uint256 epoch => EpochState) internal _epochs;
    mapping(uint256 epoch => mapping(address account => uint256)) public workOf;
    mapping(uint256 epoch => mapping(address account => bool)) public claimed;
    mapping(bytes32 solutionKey => bool) public spent;

    uint256 public lastOpenedEpoch;
    /// @notice True once the first epoch has been opened.
    bool public started;
    bytes32 public entropy;
    /// @notice Sequential number of accepted proofs (the protocol's "inscription number").
    uint256 public proofCount;
    /// @notice Sum of all epoch rewards assigned so far; never exceeds `maxSupply`, so claims can never hit the cap.
    uint256 public emissionAssigned;
    uint256[] internal _tierHashrate;
    uint256[] internal _tierReward;

    /// @dev challenge = keccak256(abi.encode(previousChallenge, entropy, epoch, parentBlockHash)); the
    ///      first epoch uses keccak256(abi.encode(JOB_TAG, chainid, this)) as its previous challenge.
    /// @param hashrate the previous epoch's verified work per second when this epoch opened (0 after an idle gap)
    /// @param reward   this epoch's emission (participation tier, trimmed to the remaining supply)
    event EpochOpened(
        uint256 indexed epoch,
        bytes32 challenge,
        uint256 minDifficulty,
        bytes32 entropy,
        bytes32 parentBlockHash,
        uint256 hashrate,
        uint256 reward
    );
    event ProofInscribed(
        uint256 indexed proofId,
        uint256 indexed epoch,
        address indexed beneficiary,
        address submitter,
        uint64 nonce,
        uint256 difficulty,
        uint16 tipBps,
        uint256 hit
    );
    event Claimed(uint256 indexed epoch, address indexed account, uint256 amount); // amount = miner's share, net of the fee
    event MiningFee(uint256 indexed epoch, address indexed account, address indexed recipient, uint256 fee);

    error InvalidConfig();
    error NotStarted();
    error EpochOutOfRange();
    error EpochNotOpen();
    error SubmissionWindowClosed();
    error DifficultyOutOfRange();
    error InvalidTip();
    error ZeroBeneficiary();
    error DuplicateSolution();
    error InsufficientWork();
    error EpochNotFinal();
    error AlreadyClaimed();
    error NothingToClaim();

    constructor(Config memory c) {
        if (
            c.epochLength == 0 || c.halvingInterval == 0 || c.targetSubmissions == 0 || c.minDifficultyFloor == 0
                || c.minDifficultyFloor > MAX_DIFFICULTY || c.initialEpochReward == 0 || c.tableSize < MIN_TABLE_SIZE
                || c.tableSize > MAX_TABLE_SIZE || (c.startTime != 0 && c.startTime < block.timestamp)
                || bytes(c.tokenName).length == 0 || bytes(c.tokenSymbol).length == 0 || c.feeBps > MAX_FEE_BPS
                || (c.feeBps != 0 && c.feeRecipient == address(0)) || c.tierHashrate.length != c.tierReward.length
                || c.tierHashrate.length > MAX_TIERS
        ) revert InvalidConfig();
        for (uint256 i; i < c.tierHashrate.length; ++i) {
            if (c.tierReward[i] == 0 || c.tierHashrate[i] == 0 || (i > 0 && c.tierHashrate[i] <= c.tierHashrate[i - 1])) {
                revert InvalidConfig();
            }
            _tierHashrate.push(c.tierHashrate[i]);
            _tierReward.push(c.tierReward[i]);
        }

        genesis = c.startTime == 0 ? block.timestamp : c.startTime;
        epochLength = c.epochLength;
        submissionGrace = c.submissionGrace;
        tableSize = c.tableSize;
        initialEpochReward = c.initialEpochReward;
        halvingInterval = c.halvingInterval;
        minDifficultyFloor = c.minDifficultyFloor;
        targetSubmissions = c.targetSubmissions;
        feeRecipient = c.feeRecipient;
        feeBps = c.feeBps;

        // Without an explicit cap: the sum over all epochs of (R >> (e / H)) is at most 2 * R * H. Either way,
        // epoch rewards are trimmed to the remaining supply when assigned, so the cap can never block a claim.
        maxSupply = c.maxSupply != 0 ? c.maxSupply : 2 * c.initialEpochReward * c.halvingInterval;
        token = new ProofToken(c.tokenName, c.tokenSymbol, maxSupply);
        lots = c.lotSize == 0 ? MiningLots(address(0)) : new MiningLots(token, c.lotSize);
    }

    // ----------------------------------------------------------------------------------------
    // Mining
    // ----------------------------------------------------------------------------------------

    /// @notice Opens the current epoch if nobody has yet. Miners call this when an epoch starts quietly.
    function openEpoch() external {
        _sync();
    }

    /// @notice Submits one Autolykos v2 solution for `epoch`, crediting `difficulty` units of work.
    /// @param tipBps share of the credited work paid to `msg.sender` (the relayer); bound into the header
    function submit(uint256 epoch, address beneficiary, uint16 tipBps, uint64 nonce, uint256 difficulty) external {
        _sync();
        if (epoch > MAX_EPOCH) revert EpochOutOfRange();
        EpochState storage es = _epochs[epoch];
        bytes32 challenge = es.challenge;
        if (challenge == bytes32(0)) revert EpochNotOpen();
        if (block.timestamp >= epochEnd(epoch) + submissionGrace) revert SubmissionWindowClosed();
        if (difficulty < es.minDifficulty || difficulty > MAX_DIFFICULTY) revert DifficultyOutOfRange();
        if (tipBps > MAX_TIP_BPS) revert InvalidTip();
        if (beneficiary == address(0)) revert ZeroBeneficiary();

        bytes32 header = _jobHeader(epoch, challenge, beneficiary, tipBps, difficulty);
        bytes32 key = keccak256(abi.encodePacked(header, nonce));
        if (spent[key]) revert DuplicateSolution();
        spent[key] = true;

        uint256 h = Autolykos2.hit(header, nonce, uint32(epoch), tableSize);
        if (h >= type(uint256).max / difficulty) revert InsufficientWork();

        uint256 tip = difficulty * tipBps / MAX_TIP_BPS;
        workOf[epoch][beneficiary] += difficulty - tip;
        if (tip != 0) workOf[epoch][msg.sender] += tip;
        es.totalWork += difficulty;
        es.submissions += 1;
        entropy = keccak256(abi.encode(entropy, key, h));

        emit ProofInscribed(++proofCount, epoch, beneficiary, msg.sender, nonce, difficulty, tipBps, h);
    }

    // ----------------------------------------------------------------------------------------
    // Rewards
    // ----------------------------------------------------------------------------------------

    /// @notice Settles `account`'s pro-rata share of a finalized epoch. Anyone may call it for any account.
    ///         `feeBps` of the share is minted to `feeRecipient` (rounded down); the rest is the miner's.
    ///         Without lots the miner's PROOF is minted to `account`; with lots it is minted to MiningLots and
    ///         credited to `account`, who then chooses lots (`issueLots`) or PROOF (`withdraw`).
    ///         Returns the miner's amount (net of the fee).
    function claim(uint256 epoch, address account) public returns (uint256 amount) {
        if (block.timestamp < epochEnd(epoch) + submissionGrace) revert EpochNotFinal();
        if (claimed[epoch][account]) revert AlreadyClaimed();
        uint256 work = workOf[epoch][account];
        if (work == 0) revert NothingToClaim();
        claimed[epoch][account] = true;
        uint256 share = Math.mulDiv(_epochs[epoch].reward, work, _epochs[epoch].totalWork);
        uint256 fee = share * feeBps / 10_000;
        amount = share - fee;
        if (fee != 0) {
            token.mint(feeRecipient, fee);
            emit MiningFee(epoch, account, feeRecipient, fee);
        }
        if (address(lots) == address(0)) {
            token.mint(account, amount);
        } else {
            // Mint the backing to MiningLots first, then credit: the entitlement is always fully backed.
            token.mint(address(lots), amount);
            lots.credit(account, amount, epoch);
        }
        emit Claimed(epoch, account, amount);
    }

    function claimMany(uint256[] calldata epochList, address account) external returns (uint256 total) {
        for (uint256 i; i < epochList.length; ++i) {
            total += claim(epochList[i], account);
        }
    }

    // ----------------------------------------------------------------------------------------
    // Views
    // ----------------------------------------------------------------------------------------

    function currentEpoch() public view returns (uint256) {
        if (block.timestamp < genesis) revert NotStarted();
        return (block.timestamp - genesis) / epochLength;
    }

    function epochEnd(uint256 epoch) public view returns (uint256) {
        return genesis + (epoch + 1) * epochLength;
    }

    /// @notice Base reward of the schedule at `epoch` (before participation tiers). The reward actually paid for
    ///         an opened epoch is `epochState(epoch).reward`.
    function epochReward(uint256 epoch) public view returns (uint256) {
        uint256 halvings = epoch / halvingInterval;
        return halvings >= 256 ? 0 : initialEpochReward >> halvings;
    }

    /// @notice Participation tier reward for `epoch` given the previous epoch's hashrate, before trimming to the cap.
    function tierReward(uint256 epoch, uint256 hashrate) public view returns (uint256 reward) {
        reward = epochReward(epoch);
        uint256 halvings = epoch / halvingInterval;
        for (uint256 i; i < _tierHashrate.length; ++i) {
            if (hashrate >= _tierHashrate[i]) reward = halvings >= 256 ? 0 : _tierReward[i] >> halvings;
        }
    }

    /// @notice Reward the next epoch would get if it opened now, from the current epoch's work so far.
    function projectedNextReward() external view returns (uint256 reward, uint256 hashrate) {
        hashrate = _epochs[lastOpenedEpoch].totalWork / epochLength;
        reward = tierReward(lastOpenedEpoch + 1, hashrate);
        uint256 left = maxSupply - emissionAssigned;
        if (reward > left) reward = left;
    }

    function tiers() external view returns (uint256[] memory hashrates, uint256[] memory rewards) {
        return (_tierHashrate, _tierReward);
    }

    function epochState(uint256 epoch) external view returns (EpochState memory) {
        return _epochs[epoch];
    }

    /// @notice The 32-byte Autolykos message a miner hashes for this job. The difficulty is part of the job:
    ///         choose it before hashing and submit with the same value.
    function jobHeader(uint256 epoch, address beneficiary, uint16 tipBps, uint256 difficulty) external view returns (bytes32) {
        bytes32 challenge = _epochs[epoch].challenge;
        if (challenge == bytes32(0)) revert EpochNotOpen();
        return _jobHeader(epoch, challenge, beneficiary, tipBps, difficulty);
    }

    /// @notice Reward `account` would receive for `epoch` (net of the mining fee) if the epoch closed with the
    ///         current work totals.
    function pendingReward(uint256 epoch, address account) external view returns (uint256) {
        uint256 total = _epochs[epoch].totalWork;
        if (total == 0 || claimed[epoch][account]) return 0;
        uint256 share = Math.mulDiv(_epochs[epoch].reward, workOf[epoch][account], total);
        return share - share * feeBps / 10_000;
    }

    // ----------------------------------------------------------------------------------------
    // Internals
    // ----------------------------------------------------------------------------------------

    function _jobHeader(uint256 epoch, bytes32 challenge, address beneficiary, uint16 tipBps, uint256 difficulty)
        internal
        view
        returns (bytes32)
    {
        return keccak256(abi.encode(JOB_TAG, block.chainid, address(this), epoch, challenge, beneficiary, tipBps, difficulty));
    }

    /// @dev Opens the current epoch. Its challenge mixes the previous challenge, a hash chain over every
    ///      accepted proof, and the parent block hash. Nobody can compute it before the block that opens
    ///      the epoch is built. The minimum difficulty retargets toward `targetSubmissions`, moving at most
    ///      2x per epoch and halving for each idle epoch. Every proof is >= the minimum, so the next
    ///      minimum never exceeds max(totalWork / targetSubmissions, previous minimum / 2).
    function _sync() internal {
        uint256 current = currentEpoch();
        if (!started) {
            started = true;
            _open(current, minDifficultyFloor, keccak256(abi.encode(JOB_TAG, block.chainid, address(this))), 0);
            return;
        }
        uint256 last = lastOpenedEpoch;
        if (current == last) return;

        EpochState storage prev = _epochs[last];
        uint256 d = prev.minDifficulty;
        uint256 next;
        if (current == last + 1) {
            next = Math.mulDiv(d, prev.submissions, targetSubmissions);
            if (next < d / 2) next = d / 2;
            if (next > d * 2) next = d * 2;
        } else {
            uint256 idle = current - last - 1;
            next = idle >= 128 ? 0 : d >> idle;
        }
        if (next < minDifficultyFloor) next = minDifficultyFloor;
        if (next > MAX_DIFFICULTY) next = MAX_DIFFICULTY;
        // Participation tier from the epoch just before (an idle gap resets to the base tier).
        _open(current, next, prev.challenge, current == last + 1 ? prev.totalWork / epochLength : 0);
    }

    function _open(uint256 epoch, uint256 minDifficulty, bytes32 previousChallenge, uint256 hashrate) internal {
        bytes32 parent = blockhash(block.number - 1);
        bytes32 challenge = keccak256(abi.encode(previousChallenge, entropy, epoch, parent));
        uint256 reward = tierReward(epoch, hashrate);
        uint256 left = maxSupply - emissionAssigned;
        if (reward > left) reward = left;
        emissionAssigned += reward;
        _epochs[epoch] = EpochState(challenge, minDifficulty, 0, 0, reward);
        lastOpenedEpoch = epoch;
        emit EpochOpened(epoch, challenge, minDifficulty, entropy, parent, hashrate, reward);
    }
}
