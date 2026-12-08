// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {Autolykos2} from "../src/lib/Autolykos2.sol";

contract Autolykos2VectorsTest is Test {
    using {_str} for uint256;

    /// Every shared vector (vectors/autolykos2.json) must match the on-chain verifier.
    function test_sharedVectors() public view {
        string memory json = vm.readFile(string.concat(vm.projectRoot(), "/../vectors/autolykos2.json"));
        string[] memory labels = abi.decode(vm.parseJson(json, ".vectors[*].label"), (string[]));
        assertGt(labels.length, 5);
        for (uint256 i; i < labels.length; ++i) {
            string memory p = string.concat(".vectors[", i._str(), "]");
            bytes32 msgHash = vm.parseJsonBytes32(json, string.concat(p, ".msg"));
            uint256 nonce = vm.parseJsonUint(json, string.concat(p, ".nonce"));
            uint256 height = vm.parseJsonUint(json, string.concat(p, ".height"));
            uint256 n = vm.parseJsonUint(json, string.concat(p, ".n"));
            uint256 expected = vm.parseJsonUint(json, string.concat(p, ".hit"));
            assertEq(Autolykos2.hit(msgHash, uint64(nonce), uint32(height), uint32(n)), expected, labels[i]);
        }
    }

    /// Differential fuzzing against the Python reference over random inputs.
    /// Run with: PROOFMINT_FFI=true forge test --ffi --match-test testFuzz_differential
    function testFuzz_differentialAgainstPython(bytes32 msgHash, uint64 nonce, uint32 height, uint32 n) public {
        vm.skip(!vm.envOr("PROOFMINT_FFI", false));
        n = uint32(bound(n, 1, type(uint32).max >> 1));
        height = uint32(bound(height, 0, type(uint32).max >> 1));
        string[] memory cmd = new string[](6);
        cmd[0] = "python";
        cmd[1] = "../reference/ffi_hit.py";
        cmd[2] = vm.toString(msgHash);
        cmd[3] = vm.toString(uint256(nonce));
        cmd[4] = vm.toString(uint256(height));
        cmd[5] = vm.toString(uint256(n));
        uint256 expected = abi.decode(vm.ffi(cmd), (uint256));
        assertEq(Autolykos2.hit(msgHash, nonce, height, n), expected);
    }
}

function _str(uint256 x) pure returns (string memory) {
    if (x == 0) return "0";
    bytes memory b;
    while (x != 0) {
        b = abi.encodePacked(bytes1(uint8(48 + x % 10)), b);
        x /= 10;
    }
    return string(b);
}
