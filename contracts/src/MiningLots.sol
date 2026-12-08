// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {ERC721} from "@openzeppelin/contracts/token/ERC721/ERC721.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {Base64} from "@openzeppelin/contracts/utils/Base64.sol";
import {Strings} from "@openzeppelin/contracts/utils/Strings.sol";

/// @title MiningLots
/// @notice Transferable ERC-721 receipts for verified mining rewards. Each lot is redeemable exactly once
///         for a fixed `lotSize` of PROOF.
///
/// Flow:
///  - `ProofMining.claim(epoch, account)` mints the account's epoch reward (computed by the unchanged
///    pro-rata rule) to this contract and calls `credit`. The PROOF behind every entitlement therefore
///    already exists and is held here: every lot is fully backed.
///  - The account owner decides what to do with its credited entitlement (`progress`):
///      * `issueLots`: turn whole multiples of `lotSize` into lots (ERC-721, unique ids, never reused);
///      * `withdraw`: take any part of it as PROOF directly (direct claims and remainders below a lot).
///    Unused entitlement simply carries forward across epochs.
///  - Anyone holding a lot may transfer it. The owner (or an approved operator) redeems it: the lot is
///    burned and `lotSize` PROOF is sent to the lot's owner.
///
/// Provenance: an account's credits form a stream; lots and withdrawals consume it in order.
/// `lotInfo(id).entitlementStart` is the lot's offset in its miner's stream, so every lot maps back to
/// `Credited` -> `Claimed` -> `ProofInscribed` events (verified Autolykos v2 work).
///
/// Invariant: token.balanceOf(this) == outstanding * lotSize + sum(progress).
contract MiningLots is ERC721 {
    using SafeERC20 for IERC20;
    using Strings for uint256;

    struct Lot {
        address miner;
        uint64 issuedAt;
        uint256 entitlementStart;
    }

    IERC20 public immutable token;
    address public immutable mining;
    uint256 public immutable lotSize;

    mapping(address account => uint256) public progress; // credited, not yet issued or withdrawn
    mapping(address account => uint256) public credited; // cumulative credited entitlement
    mapping(address account => uint256) public consumed; // cumulative issued-as-lots + withdrawn
    mapping(uint256 id => Lot) internal _lots;

    uint256 public nextLotId = 1;
    uint256 public outstanding; // issued and not yet redeemed
    uint256 public totalIssued;
    uint256 public totalRedeemed;
    uint256 public totalWithdrawn;

    event Credited(address indexed account, uint256 indexed epoch, uint256 amount);
    event LotIssued(uint256 indexed id, address indexed miner, uint256 entitlementStart);
    event Redeemed(uint256 indexed id, address indexed owner, uint256 amount);
    event Withdrawn(address indexed account, address indexed to, uint256 amount);

    error OnlyMining();
    error NothingToIssue();
    error InsufficientProgress();
    error NotAuthorized();
    error ZeroAmount();

    constructor(IERC20 token_, uint256 lotSize_) ERC721("ProofMint Mining Lot", "PMLOT") {
        token = token_;
        mining = msg.sender;
        lotSize = lotSize_;
    }

    /// @notice Records `amount` of verified entitlement for `account`. Only ProofMining calls this, right
    ///         after minting the same amount of PROOF to this contract.
    function credit(address account, uint256 amount, uint256 epoch) external {
        if (msg.sender != mining) revert OnlyMining();
        progress[account] += amount;
        credited[account] += amount;
        emit Credited(account, epoch, amount);
    }

    /// @notice Turns up to `maxLots` whole lots of the caller's entitlement into ERC-721 lots.
    function issueLots(uint256 maxLots) external returns (uint256 firstId, uint256 count) {
        uint256 available = progress[msg.sender] / lotSize;
        count = available < maxLots ? available : maxLots;
        if (count == 0) revert NothingToIssue();
        progress[msg.sender] -= count * lotSize;
        firstId = nextLotId;
        nextLotId = firstId + count;
        outstanding += count;
        totalIssued += count;
        uint256 start = consumed[msg.sender];
        consumed[msg.sender] = start + count * lotSize;
        for (uint256 i; i < count; ++i) {
            uint256 id = firstId + i;
            _lots[id] = Lot(msg.sender, uint64(block.timestamp), start + i * lotSize);
            _mint(msg.sender, id); // _mint, not _safeMint: no external call during issuance
            emit LotIssued(id, msg.sender, start + i * lotSize);
        }
    }

    /// @notice Withdraws `amount` of the caller's unissued entitlement as PROOF to `to`.
    function withdraw(uint256 amount, address to) external {
        if (amount == 0) revert ZeroAmount();
        if (amount > progress[msg.sender]) revert InsufficientProgress();
        progress[msg.sender] -= amount;
        consumed[msg.sender] += amount;
        totalWithdrawn += amount;
        emit Withdrawn(msg.sender, to, amount);
        token.safeTransfer(to, amount);
    }

    /// @notice Burns lot `id` and pays `lotSize` PROOF to its owner. Callable by the owner or an approved operator.
    function redeem(uint256 id) public {
        address owner = _requireOwned(id);
        if (!_isAuthorized(owner, msg.sender, id)) revert NotAuthorized();
        _burn(id);
        outstanding -= 1;
        totalRedeemed += 1;
        emit Redeemed(id, owner, lotSize);
        token.safeTransfer(owner, lotSize);
    }

    function redeemMany(uint256[] calldata ids) external {
        for (uint256 i; i < ids.length; ++i) {
            redeem(ids[i]);
        }
    }

    // ------------------------------------------------------------------------------------------- views

    /// @notice Provenance of a lot. Remains readable after redemption.
    function lotInfo(uint256 id) external view returns (Lot memory) {
        return _lots[id];
    }

    function isRedeemed(uint256 id) external view returns (bool) {
        return id < nextLotId && id != 0 && _ownerOf(id) == address(0);
    }

    /// @notice Liabilities the contract must hold PROOF for: outstanding lots plus unissued entitlement.
    function backingRequired(uint256 sumOfProgress) external view returns (uint256) {
        return outstanding * lotSize + sumOfProgress;
    }

    function tokenURI(uint256 id) public view override returns (string memory) {
        _requireOwned(id);
        Lot memory l = _lots[id];
        string memory json = string.concat(
            '{"name":"ProofMint Mining Lot #', id.toString(),
            '","description":"Redeemable once for a fixed amount of PROOF earned by verified Autolykos v2 GPU work.",',
            '"attributes":[{"trait_type":"PROOF entitlement (wei)","value":"', lotSize.toString(),
            '"},{"trait_type":"Miner","value":"', Strings.toHexString(l.miner),
            '"},{"trait_type":"Entitlement start (wei)","value":"', l.entitlementStart.toString(),
            '"},{"trait_type":"Issued at","display_type":"date","value":', uint256(l.issuedAt).toString(), "}]}"
        );
        return string.concat("data:application/json;base64,", Base64.encode(bytes(json)));
    }
}
