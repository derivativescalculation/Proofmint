// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title Autolykos2
/// @notice On-chain verifier for the Autolykos v2 proof-of-work hit function, bit-exact with
///         Ergo's `AutolykosPowScheme.hitForVersion2ForMessage`.
/// @dev Every BLAKE2b-256 hash is computed with the BLAKE2b `F` compression precompile
///      (EIP-152, address 0x09), which is live on BNB Smart Chain mainnet and testnet.
///
///      hit(msg, nonce, h, N):
///        i     = BE64(last 8 bytes of H(msg || nonce)) mod N
///        f     = element(i)                                   (31 bytes)
///        J     = 32 indexes from H(f || msg || nonce)
///        hit   = H(BE256(sum of element(j) for j in J))
///      element(j) = last 31 bytes of H(BE32(j) || BE32(h) || M), M = BE64(0) || ... || BE64(1023)
///
///      Verifying one nonce costs 33 element evaluations x 65 compressions. A miner reads those
///      elements from a precomputed table of N elements, which makes mining memory-bound.
library Autolykos2 {
    /// @notice Computes the Autolykos v2 hit for a 32-byte message, nonce, height and table size.
    /// @param msgHash 32-byte message (ProofMint job header hash)
    /// @param nonce   8-byte nonce, hashed big-endian
    /// @param height  table seed `h` (ProofMint uses the epoch number), hashed as 4 bytes big-endian
    /// @param n       table size N (number of elements)
    function hit(bytes32 msgHash, uint64 nonce, uint32 height, uint32 n) internal view returns (uint256 result) {
        assembly ("memory-safe") {
            // Precompile input layout (213 bytes):
            //   [0,4) rounds BE | [4,68) state h | [68,196) message block m | [196,212) counter t LE | [212] final flag
            function init(b) {
                mstore(b, shl(224, 12))
                // BLAKE2b-256 IV (h0 ^= 0x01010020), little-endian words
                mstore(add(b, 4), 0x28c9bdf267e6096a3ba7ca8485ae67bb2bf894fe72f36e3cf1361d5f3af54fa5)
                mstore(add(b, 36), 0xd182e6ad7f520e511f6c3e2b8c68059b6bbd41fbabd9831f79217e1319cde05b)
            }

            // Counter t < 65536 for every input we hash, so two little-endian bytes suffice.
            function compress(b, t, last) {
                mstore(add(b, 196), or(or(shl(248, and(t, 0xff)), shl(240, shr(8, t))), shl(120, last)))
                if iszero(staticcall(gas(), 0x09, b, 213, add(b, 4), 64)) { revert(0, 0) }
            }

            function digest(b) -> d {
                d := mload(add(b, 4))
            }

            // element(j) over the 8200-byte input BE32(j) || BE32(h) || M: 64 full blocks + 8 bytes.
            // Each 128-byte block is 16 big-endian 64-bit lanes; in block k lane l holds 16k - 1 + l,
            // except block 0 lane 0, which holds (j << 32) | h. Each 32-byte word packs 4 lanes, so the
            // word starting at lane value a is a * P + C.
            function element(b, j, h) -> v {
                let P := 0x0000000000000001000000000000000100000000000000010000000000000001
                let C := 0x0000000000000000000000000000000100000000000000020000000000000003
                let m := add(b, 68)
                init(b)
                mstore(m, or(shl(192, or(shl(32, j), h)), 0x0000000000000000000000000000000000000000000000010000000000000002))
                mstore(add(m, 32), add(mul(3, P), C))
                mstore(add(m, 64), add(mul(7, P), C))
                mstore(add(m, 96), add(mul(11, P), C))
                compress(b, 128, 0)
                for { let k := 1 } lt(k, 64) { k := add(k, 1) } {
                    let base := sub(shl(4, k), 1)
                    mstore(m, add(mul(base, P), C))
                    mstore(add(m, 32), add(mul(add(base, 4), P), C))
                    mstore(add(m, 64), add(mul(add(base, 8), P), C))
                    mstore(add(m, 96), add(mul(add(base, 12), P), C))
                    compress(b, shl(7, add(k, 1)), 0)
                }
                mstore(m, shl(192, 1023))
                mstore(add(m, 32), 0)
                mstore(add(m, 64), 0)
                mstore(add(m, 96), 0)
                compress(b, 8200, 1)
                v := and(digest(b), 0x00ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff)
            }

            nonce := and(nonce, 0xffffffffffffffff)
            height := and(height, 0xffffffff)
            n := and(n, 0xffffffff)
            if iszero(n) { revert(0, 0) }

            let b := mload(0x40)
            mstore(0x40, add(b, 320))
            let m := add(b, 68)
            let s := add(b, 256)

            // i = BE64(last 8 bytes of H(msg || nonce)) mod N
            init(b)
            mstore(m, msgHash)
            mstore(add(m, 32), shl(192, nonce))
            mstore(add(m, 64), 0)
            mstore(add(m, 96), 0)
            compress(b, 40, 1)
            let f := element(b, mod(and(digest(b), 0xffffffffffffffff), n), height)

            // indexes from H(f[31] || msg[32] || nonce[8]), read as 4-byte windows of digest || digest[0..3]
            init(b)
            mstore(m, shl(8, f))
            mstore(add(m, 31), msgHash)
            mstore(add(m, 63), shl(192, nonce))
            mstore(add(m, 95), 0)
            mstore(add(m, 96), 0)
            compress(b, 71, 1)
            mstore(s, digest(b))
            mstore(add(s, 32), digest(b))

            // The sum of 32 values below 2^248 is below 2^253, so it cannot overflow.
            let total := 0
            for { let t := 0 } lt(t, 32) { t := add(t, 1) } {
                total := add(total, element(b, mod(shr(224, mload(add(s, t))), n), height))
            }

            init(b)
            mstore(m, total)
            mstore(add(m, 32), 0)
            mstore(add(m, 64), 0)
            mstore(add(m, 96), 0)
            compress(b, 32, 1)
            result := digest(b)
        }
    }
}
