# Trading PROOF and mining lots

ProofMint has two peer-to-peer markets on BNB Smart Chain. Nobody holds your funds: orders are escrowed by the
contracts and settle on-chain. There is no market maker and no guaranteed liquidity. There may be no buyer or
seller at any price.

## When

The website's trading pages open 7 days after mining starts (2026-12-16 08:30 UTC). This is a website setting (D-021), not a contract
rule: the market contracts have no time lock, and PROOF can be transferred as soon as it is claimed. Early
prices can be thin and volatile.

## PROOF market (`ProofMarket`)

| | |
|---|---|
| Pairs | PROOF against USDT, USDC or WBNB (BNB Chain versions, all 18 decimals) |
| Orders | Sell PROOF (the PROOF is escrowed) or buy PROOF (the quote token is escrowed). Fixed price, partial fills, optional expiry |
| Taker fee | 0.5% of the quote amount, paid by the taker, sent to the Treasury contract. Makers pay no fee |
| Protection | Market orders set a maximum spend or minimum receipt plus a deadline; prices cannot change under you |
| Cancel | The maker can cancel any time and gets the unfilled escrow back. Expired orders can be closed by anyone, and the escrow goes back to the maker |

## Lot market (`LotMarket`)

A mining lot is an NFT that can be redeemed once for exactly 10 PROOF from the lots contract.

| | |
|---|---|
| List | The owner lists a lot at a fixed price in USDT, USDC or WBNB. The lot is escrowed until it sells or is cancelled |
| Buy | The buyer pays the price plus a 0.5% fee |
| Bid | Anyone can bid a price per lot for any lot, for one or more lots. The bid is escrowed. Owners can sell into it and receive the bid price minus the 0.5% fee |
| Redeemed lots | A redeemed lot is burned and can't be listed or sold. A listed (escrowed) lot can't be redeemed until the listing is cancelled |

## Approvals

Selling PROOF, buying with a quote token, or listing lots needs a token or NFT approval first. The site asks only
for the amount it needs. You can revoke approvals in your wallet or with any approval manager.

## Risks

- Prices are set by users. Lots can trade above or below 10 PROOF.
- The contracts are immutable and have not had an external security audit (D-018).
- USDT and USDC on BNB Chain are upgradeable token contracts run by their issuers.
