// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {Autolykos2} from "../src/lib/Autolykos2.sol";

contract Autolykos2Harness {
    function hit(bytes32 msgHash, uint64 nonce, uint32 height, uint32 n) external view returns (uint256) {
        return Autolykos2.hit(msgHash, nonce, height, n);
    }
}

contract Autolykos2Test is Test {
    Autolykos2Harness internal harness;

    function setUp() public {
        harness = new Autolykos2Harness();
    }

    /// Ergo AutolykosPowSchemeSpec: "test vectors for first increase in N value (height 614,400)".
    function test_ergoVectorHeight614400() public view {
        uint256 h = harness.hit(
            0x548c3e602a8f36f8f2738f5f643b02425038044d98543a51cabaa9785e7e864f, 0x3105, 614400, 70464240
        );
        assertEq(h, 0x0002fcb113fe65e5754959872dfdbffea0489bf830beb4961ddc0e9e66a1412a);
    }

    function test_gasOfSingleVerification() public {
        uint256 before = gasleft();
        harness.hit(keccak256("job"), 42, 7, 1 << 26);
        emit log_named_uint("Autolykos2.hit gas (incl. external call)", before - gasleft());
    }
}
