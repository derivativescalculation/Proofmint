// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {ERC721} from "@openzeppelin/contracts/token/ERC721/ERC721.sol";

contract MockERC721 is ERC721 {
    constructor() ERC721("Mock Lot", "MLOT") {}

    function mint(address to, uint256 id) external {
        _mint(to, id);
    }
}
