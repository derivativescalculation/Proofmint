// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {ERC20Capped} from "@openzeppelin/contracts/token/ERC20/extensions/ERC20Capped.sol";
import {ERC20Permit} from "@openzeppelin/contracts/token/ERC20/extensions/ERC20Permit.sol";

/// @title ProofToken ($PROOF)
/// @notice Plain BEP-20 token with a hard cap. The only account that can mint is the
///         ProofMining contract that deploys it. There is no owner, pause, blacklist,
///         transfer fee or upgrade path. Name and symbol are set by the deployer so that test
///         deployments (e.g. "ProofMint Test" / tPROOF) can never be mistaken for $PROOF.
contract ProofToken is ERC20, ERC20Capped, ERC20Permit {
    address public immutable minter;

    error OnlyMinter();

    constructor(string memory name_, string memory symbol_, uint256 cap_)
        ERC20(name_, symbol_)
        ERC20Capped(cap_)
        ERC20Permit(name_)
    {
        minter = msg.sender;
    }

    function mint(address to, uint256 amount) external {
        if (msg.sender != minter) revert OnlyMinter();
        _mint(to, amount);
    }

    function _update(address from, address to, uint256 value) internal override(ERC20, ERC20Capped) {
        super._update(from, to, value);
    }
}
