// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {MerkleProof} from "@openzeppelin/contracts/utils/cryptography/MerkleProof.sol";

interface IMiningLotsWithdraw {
    function progress(address account) external view returns (uint256);
    function withdraw(uint256 amount, address to) external;
}

/// @title PoolPayout
/// @notice Non-custodial reward distribution for one mining pool.
///
/// The pool mines with this contract as its beneficiary, so ProofMining mints the pool's rewards
/// straight into it and the operator never holds miners' funds. For each settled epoch the
/// operator publishes:
///  - a Merkle root of (account, amount) payouts, including its own fee as a normal leaf,
///  - the hash and URI of the full share log, which lists every accepted share (nonce, difficulty,
///    miner). Every share in the log is a valid Autolykos v2 proof that anyone can re-verify.
/// Miners claim their own leaves. The operator can only allocate tokens the contract actually
/// holds and has not already allocated, and has no way to withdraw anything.
contract PoolPayout {
    using SafeERC20 for IERC20;

    struct Round {
        bytes32 root;
        uint256 total;
        uint256 claimed;
        uint256 epoch;
        bytes32 shareLogHash;
        string shareLogUri;
    }

    IERC20 public immutable token;
    address public immutable operator;
    /// @notice MiningLots of the ProofMining deployment, or address(0) when lots are disabled. With lots
    ///         enabled the pool's rewards are credited there and pulled here as PROOF with `pullFromLots`.
    IMiningLotsWithdraw public immutable lots;
    uint16 public immutable feeBps;

    Round[] internal _rounds;
    mapping(uint256 round => mapping(address account => bool)) public claimed;
    /// @notice Tokens allocated to published rounds and not yet claimed.
    uint256 public outstanding;

    event RoundPublished(
        uint256 indexed round, uint256 indexed epoch, bytes32 root, uint256 total, bytes32 shareLogHash, string shareLogUri
    );
    event PayoutClaimed(uint256 indexed round, address indexed account, uint256 amount);

    error NotOperator();
    error InsufficientUnallocated();
    error AlreadyClaimed();
    error InvalidProof();
    error ZeroOperator();

    constructor(IERC20 token_, address operator_, uint16 feeBps_, IMiningLotsWithdraw lots_) {
        if (operator_ == address(0)) revert ZeroOperator();
        token = token_;
        operator = operator_;
        feeBps = feeBps_;
        lots = lots_;
    }

    /// @notice Moves this pool's credited entitlement from MiningLots into this contract as PROOF.
    ///         Permissionless: funds can only ever come here.
    function pullFromLots() external returns (uint256 amount) {
        amount = lots.progress(address(this));
        if (amount != 0) lots.withdraw(amount, address(this));
    }

    function unallocated() public view returns (uint256) {
        return token.balanceOf(address(this)) - outstanding;
    }

    function publish(uint256 epoch, bytes32 root, uint256 total, bytes32 shareLogHash, string calldata shareLogUri)
        external
        returns (uint256 round)
    {
        if (msg.sender != operator) revert NotOperator();
        if (total > unallocated()) revert InsufficientUnallocated();
        outstanding += total;
        round = _rounds.length;
        _rounds.push(Round(root, total, 0, epoch, shareLogHash, shareLogUri));
        emit RoundPublished(round, epoch, root, total, shareLogHash, shareLogUri);
    }

    /// @notice Pays `account` its leaf in `round`. Anyone may call it for any account.
    function claim(uint256 round, address account, uint256 amount, bytes32[] calldata proof) external {
        Round storage r = _rounds[round];
        if (claimed[round][account]) revert AlreadyClaimed();
        bytes32 leaf = keccak256(bytes.concat(keccak256(abi.encode(account, amount))));
        if (!MerkleProof.verifyCalldata(proof, r.root, leaf)) revert InvalidProof();
        claimed[round][account] = true;
        r.claimed += amount;
        // A root whose leaves sum past its published total can't drain other rounds' allocations.
        if (r.claimed > r.total) revert InvalidProof();
        outstanding -= amount;
        token.safeTransfer(account, amount);
        emit PayoutClaimed(round, account, amount);
    }

    function roundCount() external view returns (uint256) {
        return _rounds.length;
    }

    function getRound(uint256 round) external view returns (Round memory) {
        return _rounds[round];
    }
}
