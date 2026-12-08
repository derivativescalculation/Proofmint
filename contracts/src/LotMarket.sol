// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";

/// @title LotMarket
/// @notice Peer-to-peer market for ProofMint mining lots (one MiningLots contract, so every lot is worth the
///         same fixed amount of PROOF). No admin, no upgrade path.
///
///  - Listings: a seller escrows a specific lot at a price in a whitelisted quote token; anyone buys it, or
///    the seller cancels and gets it back.
///  - Bids: a buyer escrows quote tokens for up to `quantity` lots at a price per lot. Because lots are
///    equal, any lot holder can fill a bid with any lot ("buy any lot <= p").
///  - The taker pays a fixed fee (set at deployment, at most 1%) in the quote token to `feeRecipient`:
///    on top of the price when buying a listing, out of the proceeds when selling into a bid.
contract LotMarket is ReentrancyGuard {
    using SafeERC20 for IERC20;

    struct Listing {
        address seller;
        address quote;
        uint128 price;
        uint64 expiry; // 0 = none
    }

    struct Bid {
        address bidder;
        address quote;
        uint128 price; // per lot
        uint64 remaining; // lots still wanted
        uint64 expiry; // 0 = none
    }

    uint256 public constant MAX_FEE_BPS = 100;

    IERC721 public immutable lots;
    address public immutable feeRecipient;
    uint256 public immutable takerFeeBps;
    mapping(address token => bool) public isQuoteToken;
    address[] internal _quoteTokens;

    mapping(uint256 lotId => Listing) public listings;
    mapping(uint256 bidId => Bid) public bids;
    uint256 public nextBidId = 1;

    event Listed(uint256 indexed lotId, address indexed seller, address indexed quote, uint256 price, uint256 expiry);
    event ListingCancelled(uint256 indexed lotId, address indexed seller);
    event LotSold(uint256 indexed lotId, address indexed seller, address indexed buyer, address quote, uint256 price, uint256 fee);
    event BidPlaced(uint256 indexed bidId, address indexed bidder, address indexed quote, uint256 price, uint256 quantity, uint256 expiry);
    event BidCancelled(uint256 indexed bidId, address indexed bidder, uint256 refunded);
    event BidFilled(uint256 indexed bidId, uint256 indexed lotId, address indexed seller, uint256 price, uint256 fee);

    error InvalidConfig();
    error UnsupportedQuote();
    error InvalidPrice();
    error NotListed();
    error NotSeller();
    error ExpiredOrder();
    error PriceAboveMax();
    error PriceBelowMin();
    error NotBidder();
    error BidExhausted();
    error DeadlinePassed();

    constructor(IERC721 lots_, address feeRecipient_, uint256 takerFeeBps_, address[] memory quotes) {
        if (address(lots_) == address(0) || feeRecipient_ == address(0) || takerFeeBps_ > MAX_FEE_BPS) revert InvalidConfig();
        lots = lots_;
        feeRecipient = feeRecipient_;
        takerFeeBps = takerFeeBps_;
        for (uint256 i; i < quotes.length; ++i) {
            if (quotes[i] == address(0) || isQuoteToken[quotes[i]]) revert InvalidConfig();
            isQuoteToken[quotes[i]] = true;
            _quoteTokens.push(quotes[i]);
        }
    }

    // ------------------------------------------------------------------------------------------- listings

    function list(uint256 lotId, address quote, uint128 price, uint64 expiry) external nonReentrant {
        if (!isQuoteToken[quote]) revert UnsupportedQuote();
        if (price == 0 || (expiry != 0 && expiry <= block.timestamp)) revert InvalidPrice();
        listings[lotId] = Listing(msg.sender, quote, price, expiry); // effects before the external call
        emit Listed(lotId, msg.sender, quote, price, expiry);
        lots.transferFrom(msg.sender, address(this), lotId); // reverts (undoing the listing) unless the caller owns or may move it
    }

    function cancelListing(uint256 lotId) external nonReentrant {
        Listing memory l = listings[lotId];
        if (l.seller == address(0)) revert NotListed();
        if (l.seller != msg.sender && (l.expiry == 0 || block.timestamp < l.expiry)) revert NotSeller();
        delete listings[lotId];
        lots.transferFrom(address(this), l.seller, lotId); // expired listings can be returned by anyone
        emit ListingCancelled(lotId, l.seller);
    }

    /// @notice Buys listed lot `lotId`; pays `price` to the seller plus the taker fee, at most `maxPrice` total.
    function buyListing(uint256 lotId, uint256 maxPrice, uint256 deadline) external nonReentrant {
        if (block.timestamp > deadline) revert DeadlinePassed();
        Listing memory l = listings[lotId];
        if (l.seller == address(0)) revert NotListed();
        if (l.expiry != 0 && block.timestamp >= l.expiry) revert ExpiredOrder();
        uint256 fee = uint256(l.price) * takerFeeBps / 10_000;
        if (uint256(l.price) + fee > maxPrice) revert PriceAboveMax();
        delete listings[lotId];
        IERC20(l.quote).safeTransferFrom(msg.sender, l.seller, l.price);
        if (fee != 0) IERC20(l.quote).safeTransferFrom(msg.sender, feeRecipient, fee);
        lots.safeTransferFrom(address(this), msg.sender, lotId);
        emit LotSold(lotId, l.seller, msg.sender, l.quote, l.price, fee);
    }

    // ------------------------------------------------------------------------------------------- bids

    function placeBid(address quote, uint128 price, uint64 quantity, uint64 expiry) external nonReentrant returns (uint256 bidId) {
        if (!isQuoteToken[quote]) revert UnsupportedQuote();
        if (price == 0 || quantity == 0 || (expiry != 0 && expiry <= block.timestamp)) revert InvalidPrice();
        IERC20(quote).safeTransferFrom(msg.sender, address(this), uint256(price) * quantity);
        bidId = nextBidId++;
        bids[bidId] = Bid(msg.sender, quote, price, quantity, expiry);
        emit BidPlaced(bidId, msg.sender, quote, price, quantity, expiry);
    }

    function cancelBid(uint256 bidId) external nonReentrant {
        Bid memory b = bids[bidId];
        if (b.remaining == 0) revert BidExhausted();
        if (b.bidder != msg.sender && (b.expiry == 0 || block.timestamp < b.expiry)) revert NotBidder();
        delete bids[bidId];
        uint256 refund = uint256(b.price) * b.remaining;
        IERC20(b.quote).safeTransfer(b.bidder, refund); // expired bids can be refunded by anyone
        emit BidCancelled(bidId, b.bidder, refund);
    }

    /// @notice Sells the caller's lots into bid `bidId`; receives price - fee per lot, at least `minPricePerLot` net.
    function sellToBid(uint256 bidId, uint256[] calldata lotIds, uint256 minPricePerLot, uint256 deadline) external nonReentrant {
        if (block.timestamp > deadline) revert DeadlinePassed();
        Bid storage b = bids[bidId];
        if (b.expiry != 0 && block.timestamp >= b.expiry) revert ExpiredOrder();
        if (lotIds.length > b.remaining || lotIds.length == 0) revert BidExhausted();
        uint256 fee = uint256(b.price) * takerFeeBps / 10_000;
        if (uint256(b.price) - fee < minPricePerLot) revert PriceBelowMin();
        b.remaining -= uint64(lotIds.length);
        address bidder = b.bidder;
        address quote = b.quote;
        uint256 price = b.price;
        if (b.remaining == 0) delete bids[bidId];
        for (uint256 i; i < lotIds.length; ++i) {
            lots.transferFrom(msg.sender, bidder, lotIds[i]); // reverts unless the caller owns or may move it
            emit BidFilled(bidId, lotIds[i], msg.sender, price, fee);
        }
        uint256 n = lotIds.length;
        IERC20(quote).safeTransfer(msg.sender, (price - fee) * n);
        if (fee != 0) IERC20(quote).safeTransfer(feeRecipient, fee * n);
    }

    function quoteTokens() external view returns (address[] memory) {
        return _quoteTokens;
    }
}
