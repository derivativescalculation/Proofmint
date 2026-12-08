// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";

/// @title Treasury
/// @notice Holds the project's realized revenue (e.g. marketplace fees in USDT/WBNB) in public
///         reserve buckets. Every movement is announced on-chain, then delayed by a timelock.
///
///  - `owner` should be a multisig (e.g. a Safe). It proposes transfers out of a reserve, which
///    become executable only after `delay`. The owner can cancel a proposal; nobody can skip
///    the delay.
///  - Tokens that arrive (fees, donations) are unassigned until the owner assigns them to a
///    reserve. Assigning is bookkeeping only and takes effect immediately.
///  - The treasury holds revenue, not emissions: ProofMining never mints to it.
contract Treasury is ReentrancyGuard {
    using SafeERC20 for IERC20;

    enum Reserve {
        Development,
        Operating,
        Security,
        Liquidity
    }

    struct Proposal {
        Reserve reserve;
        IERC20 token;
        address to;
        uint256 amount;
        uint64 executableAt;
        bool done;
        string memo;
    }

    address public immutable owner;
    uint256 public immutable delay;

    mapping(Reserve => mapping(IERC20 => uint256)) public reserveBalance;
    mapping(IERC20 => uint256) public assignedTotal;
    Proposal[] internal _proposals;

    event Assigned(Reserve indexed reserve, IERC20 indexed token, uint256 amount);
    event Reassigned(Reserve indexed from, Reserve indexed to, IERC20 indexed token, uint256 amount);
    event Proposed(uint256 indexed id, Reserve indexed reserve, IERC20 indexed token, address to, uint256 amount, uint256 executableAt, string memo);
    event Executed(uint256 indexed id);
    event Cancelled(uint256 indexed id);

    error NotOwner();
    error InsufficientReserve();
    error TooEarly();
    error AlreadyDone();
    error InvalidConfig();

    constructor(address owner_, uint256 delay_) {
        if (owner_ == address(0) || delay_ == 0) revert InvalidConfig();
        owner = owner_;
        delay = delay_;
    }

    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner();
        _;
    }

    function unassigned(IERC20 token) public view returns (uint256) {
        return token.balanceOf(address(this)) - assignedTotal[token];
    }

    function assign(Reserve reserve, IERC20 token, uint256 amount) external onlyOwner {
        if (amount > unassigned(token)) revert InsufficientReserve();
        reserveBalance[reserve][token] += amount;
        assignedTotal[token] += amount;
        emit Assigned(reserve, token, amount);
    }

    function reassign(Reserve from, Reserve to, IERC20 token, uint256 amount) external onlyOwner {
        if (amount > reserveBalance[from][token]) revert InsufficientReserve();
        reserveBalance[from][token] -= amount;
        reserveBalance[to][token] += amount;
        emit Reassigned(from, to, token, amount);
    }

    function propose(Reserve reserve, IERC20 token, address to, uint256 amount, string calldata memo)
        external
        onlyOwner
        returns (uint256 id)
    {
        if (amount > reserveBalance[reserve][token]) revert InsufficientReserve();
        reserveBalance[reserve][token] -= amount; // earmark now, so proposals can't overspend a reserve
        id = _proposals.length;
        uint64 at = uint64(block.timestamp + delay);
        _proposals.push(Proposal(reserve, token, to, amount, at, false, memo));
        emit Proposed(id, reserve, token, to, amount, at, memo);
    }

    function cancel(uint256 id) external onlyOwner {
        Proposal storage p = _proposals[id];
        if (p.done) revert AlreadyDone();
        p.done = true;
        reserveBalance[p.reserve][p.token] += p.amount;
        emit Cancelled(id);
    }

    /// @notice Executes a matured proposal. Anyone may trigger it once the delay has passed.
    function execute(uint256 id) external nonReentrant {
        Proposal storage p = _proposals[id];
        if (p.done) revert AlreadyDone();
        if (block.timestamp < p.executableAt) revert TooEarly();
        p.done = true;
        assignedTotal[p.token] -= p.amount;
        p.token.safeTransfer(p.to, p.amount);
        emit Executed(id);
    }

    function proposalCount() external view returns (uint256) {
        return _proposals.length;
    }

    function getProposal(uint256 id) external view returns (Proposal memory) {
        return _proposals[id];
    }
}
