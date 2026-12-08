// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {EnumerableSet} from "@openzeppelin/contracts/utils/structs/EnumerableSet.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";

/// @title ProofMarket
/// @notice Peer-to-peer limit-order market for $PROOF with on-chain escrow. No AMM and no seeded liquidity.
///
///  - Makers post limit orders that escrow what they offer: PROOF for sell orders, a whitelisted
///    quote token (e.g. USDT, USDC, WBNB) for buy orders. Orders can be partially filled,
///    cancelled at any time, and given an expiry.
///  - Takers choose which orders to fill. There is no on-chain matching loop, so gas is bounded
///    by the caller's own list. Every fill is atomic: both sides settle in the same transaction.
///  - A fixed taker fee (set at deployment, at most 1%) is charged in the quote token and sent to
///    `feeRecipient`. Makers pay no fee. There is no admin and no upgrade path.
///
/// Price is quote-token base units per 1 PROOF (1e18 base units of PROOF).
contract ProofMarket is ReentrancyGuard {
    using SafeERC20 for IERC20;
    using EnumerableSet for EnumerableSet.UintSet;

    enum Side {
        Sell, // maker sells PROOF for quote
        Buy // maker buys PROOF with quote
    }

    struct Order {
        address maker;
        Side side;
        address quote;
        uint128 price;
        uint128 remaining; // PROOF still to trade
        uint128 escrowQuote; // quote still escrowed (buy orders)
        uint64 createdAt;
        uint64 expiry; // 0 = no expiry
    }

    uint256 public constant ONE = 1e18;
    uint256 public constant MAX_FEE_BPS = 100;

    IERC20 public immutable proof;
    address public immutable feeRecipient;
    uint256 public immutable takerFeeBps;
    uint256 public immutable minOrderAmount;

    mapping(address token => bool) public isQuoteToken;
    address[] internal _quoteTokens;
    mapping(uint256 id => Order) internal _orders;
    EnumerableSet.UintSet internal _active;
    uint256 public nextOrderId = 1;

    event OrderPlaced(
        uint256 indexed id,
        address indexed maker,
        Side side,
        address indexed quote,
        uint256 price,
        uint256 amount,
        uint256 expiry
    );
    event OrderClosed(uint256 indexed id, address indexed maker, uint256 refundedProof, uint256 refundedQuote, bool cancelled);
    /// @dev Price, side and quote token are fixed per order and logged once in OrderPlaced (join on `id`).
    event Trade(uint256 indexed id, address indexed maker, address indexed taker, uint256 amount, uint256 quoteAmount, uint256 fee);

    error InvalidConfig();
    error UnsupportedQuote();
    error InvalidOrder();
    error NotMaker();
    error OrderNotActive();
    error NotExpired();
    error Expired();
    error LengthMismatch();
    error NothingFilled();
    error SlippageExceeded();

    constructor(IERC20 proof_, address feeRecipient_, uint256 takerFeeBps_, uint256 minOrderAmount_, address[] memory quotes) {
        if (address(proof_) == address(0) || feeRecipient_ == address(0) || takerFeeBps_ > MAX_FEE_BPS) {
            revert InvalidConfig();
        }
        proof = proof_;
        feeRecipient = feeRecipient_;
        takerFeeBps = takerFeeBps_;
        minOrderAmount = minOrderAmount_;
        for (uint256 i; i < quotes.length; ++i) {
            if (quotes[i] == address(0) || quotes[i] == address(proof_) || isQuoteToken[quotes[i]]) revert InvalidConfig();
            isQuoteToken[quotes[i]] = true;
            _quoteTokens.push(quotes[i]);
        }
    }

    // ----------------------------------------------------------------------------------------
    // Makers
    // ----------------------------------------------------------------------------------------

    function placeSell(address quote, uint128 price, uint128 amount, uint64 expiry) external nonReentrant returns (uint256 id) {
        _validate(quote, price, amount, expiry);
        proof.safeTransferFrom(msg.sender, address(this), amount);
        id = _store(Side.Sell, quote, price, amount, 0, expiry);
    }

    function placeBuy(address quote, uint128 price, uint128 amount, uint64 expiry) external nonReentrant returns (uint256 id) {
        _validate(quote, price, amount, expiry);
        uint256 escrow = Math.mulDiv(amount, price, ONE, Math.Rounding.Ceil);
        if (escrow == 0 || escrow > type(uint128).max) revert InvalidOrder();
        IERC20(quote).safeTransferFrom(msg.sender, address(this), escrow);
        id = _store(Side.Buy, quote, price, amount, uint128(escrow), expiry);
    }

    function cancel(uint256 id) external nonReentrant {
        Order storage o = _orders[id];
        if (!_active.contains(id)) revert OrderNotActive();
        if (o.maker != msg.sender) revert NotMaker();
        _close(id, o, true);
    }

    /// @notice Refunds an expired order to its maker. Anyone may call it to tidy the book.
    function closeExpired(uint256 id) external nonReentrant {
        Order storage o = _orders[id];
        if (!_active.contains(id)) revert OrderNotActive();
        if (o.expiry == 0 || block.timestamp < o.expiry) revert NotExpired();
        _close(id, o, false);
    }

    // ----------------------------------------------------------------------------------------
    // Takers
    // ----------------------------------------------------------------------------------------

    /// @notice Buys PROOF from the given sell orders, up to `amounts[i]` from each.
    /// @dev Orders that were filled, cancelled or expired in the meantime are skipped instead of
    ///      reverting, so a taker racing other takers still gets whatever is left. The total spent
    ///      (including fee) is bounded by `maxQuoteIn`.
    function buy(address quote, uint256[] calldata ids, uint256[] calldata amounts, uint256 maxQuoteIn, uint256 deadline)
        external
        nonReentrant
        returns (uint256 filled, uint256 quoteIn)
    {
        if (ids.length != amounts.length) revert LengthMismatch();
        if (block.timestamp > deadline) revert Expired();
        uint256 fees;
        for (uint256 i; i < ids.length; ++i) {
            (uint256 amt, uint256 cost, uint256 fee) = _takeSell(ids[i], amounts[i], quote);
            filled += amt;
            quoteIn += cost + fee;
            fees += fee;
        }
        if (filled == 0) revert NothingFilled();
        if (quoteIn > maxQuoteIn) revert SlippageExceeded();
        if (fees != 0) IERC20(quote).safeTransferFrom(msg.sender, feeRecipient, fees);
        proof.safeTransfer(msg.sender, filled);
    }

    /// @notice Sells PROOF into the given buy orders, up to `amounts[i]` to each. Receives at least `minQuoteOut` after fees.
    function sell(address quote, uint256[] calldata ids, uint256[] calldata amounts, uint256 minQuoteOut, uint256 deadline)
        external
        nonReentrant
        returns (uint256 filled, uint256 quoteOut)
    {
        if (ids.length != amounts.length) revert LengthMismatch();
        if (block.timestamp > deadline) revert Expired();
        uint256 fees;
        for (uint256 i; i < ids.length; ++i) {
            (uint256 amt, uint256 proceeds, uint256 fee) = _takeBuy(ids[i], amounts[i], quote);
            filled += amt;
            quoteOut += proceeds - fee;
            fees += fee;
        }
        if (filled == 0) revert NothingFilled();
        if (quoteOut < minQuoteOut) revert SlippageExceeded();
        if (fees != 0) IERC20(quote).safeTransfer(feeRecipient, fees);
        IERC20(quote).safeTransfer(msg.sender, quoteOut);
    }

    // ----------------------------------------------------------------------------------------
    // Views
    // ----------------------------------------------------------------------------------------

    function getOrder(uint256 id) external view returns (Order memory) {
        return _orders[id];
    }

    function isActive(uint256 id) external view returns (bool) {
        return _active.contains(id);
    }

    function activeOrderCount() external view returns (uint256) {
        return _active.length();
    }

    /// @notice Pages through active order ids (unordered). Front-ends sort them into a book.
    function activeOrders(uint256 offset, uint256 limit) external view returns (uint256[] memory ids, Order[] memory list) {
        uint256 n = _active.length();
        uint256 end = Math.min(n, offset + limit);
        uint256 len = end > offset ? end - offset : 0;
        ids = new uint256[](len);
        list = new Order[](len);
        for (uint256 i; i < len; ++i) {
            ids[i] = _active.at(offset + i);
            list[i] = _orders[ids[i]];
        }
    }

    function quoteTokens() external view returns (address[] memory) {
        return _quoteTokens;
    }

    // ----------------------------------------------------------------------------------------
    // Internals
    // ----------------------------------------------------------------------------------------

    function _validate(address quote, uint128 price, uint128 amount, uint64 expiry) internal view {
        if (!isQuoteToken[quote]) revert UnsupportedQuote();
        if (price == 0 || amount == 0 || amount < minOrderAmount) revert InvalidOrder();
        if (expiry != 0 && expiry <= block.timestamp) revert InvalidOrder();
    }

    function _store(Side side, address quote, uint128 price, uint128 amount, uint128 escrow, uint64 expiry)
        internal
        returns (uint256 id)
    {
        id = nextOrderId++;
        Order storage o = _orders[id];
        o.maker = msg.sender;
        o.side = side;
        o.quote = quote;
        o.price = price;
        o.remaining = amount;
        o.escrowQuote = escrow;
        o.createdAt = uint64(block.timestamp);
        o.expiry = expiry;
        _active.add(id);
        emit OrderPlaced(id, msg.sender, side, quote, price, amount, expiry);
    }

    /// @dev Fills up to `want` PROOF from sell order `id`; the taker pays the maker directly. Stale orders yield zeros.
    function _takeSell(uint256 id, uint256 want, address quote) internal returns (uint256 amt, uint256 cost, uint256 fee) {
        Order storage o = _orders[id];
        if (!_fillable(id, o, Side.Sell, quote)) return (0, 0, 0);
        amt = Math.min(want, o.remaining);
        if (amt == 0) return (0, 0, 0);
        cost = Math.mulDiv(amt, o.price, ONE, Math.Rounding.Ceil);
        fee = cost * takerFeeBps / 10_000;
        o.remaining -= uint128(amt);
        IERC20(quote).safeTransferFrom(msg.sender, o.maker, cost);
        emit Trade(id, o.maker, msg.sender, amt, cost, fee);
        if (o.remaining == 0) _close(id, o, false);
    }

    /// @dev Fills up to `want` PROOF into buy order `id`; the taker sends PROOF to the maker directly.
    function _takeBuy(uint256 id, uint256 want, address quote) internal returns (uint256 amt, uint256 proceeds, uint256 fee) {
        Order storage o = _orders[id];
        if (!_fillable(id, o, Side.Buy, quote)) return (0, 0, 0);
        amt = Math.min(want, o.remaining);
        proceeds = Math.mulDiv(amt, o.price, ONE);
        if (proceeds == 0) return (0, 0, 0);
        fee = proceeds * takerFeeBps / 10_000;
        o.remaining -= uint128(amt);
        o.escrowQuote -= uint128(proceeds); // escrow was rounded up at placement, so it always covers floor fills
        proof.safeTransferFrom(msg.sender, o.maker, amt);
        emit Trade(id, o.maker, msg.sender, amt, proceeds, fee);
        if (o.remaining == 0) _close(id, o, false);
    }

    function _fillable(uint256 id, Order storage o, Side side, address quote) internal view returns (bool) {
        return _active.contains(id) && o.side == side && o.quote == quote && o.maker != msg.sender
            && (o.expiry == 0 || block.timestamp < o.expiry);
    }

    function _close(uint256 id, Order storage o, bool cancelled) internal {
        _active.remove(id);
        uint256 refundProof = o.side == Side.Sell ? o.remaining : 0;
        uint256 refundQuote = o.escrowQuote;
        o.remaining = 0;
        o.escrowQuote = 0;
        if (refundProof != 0) proof.safeTransfer(o.maker, refundProof);
        if (refundQuote != 0) IERC20(o.quote).safeTransfer(o.maker, refundQuote);
        emit OrderClosed(id, o.maker, refundProof, refundQuote, cancelled);
    }
}
