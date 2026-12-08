import { createConfig, custom, http, type Transport } from "wagmi";
import { bsc, bscTestnet } from "viem/chains";
import { injected } from "wagmi/connectors";
import { defineChain, type Chain } from "viem";

export const CHAIN_NAMES: Record<number, string> = { 56: "BNB Chain", 97: "BSC Testnet" };

/** Trust Wallet `coin_id` per chain (20000714 = BNB Chain, 60 = Ethereum). */
export const TRUST_COIN_ID: Record<number, number> = { 56: 20000714, 97: 20000714, 1: 60 };

/** Chain name TokenPocket expects in its `tpdapp://open` parameters. */
export const TOKENPOCKET_CHAIN: Record<number, string> = { 56: "BSC", 97: "BSC", 1: "ETH" };

export function chainFor(id: number): Chain {
  if (id === bsc.id) return bsc;
  if (id === bscTestnet.id) return bscTestnet;
  // Local development chains (anvil): reads go through the wallet itself.
  return defineChain({
    id,
    name: `Chain ${id}`,
    nativeCurrency: { name: "Ether", symbol: "ETH", decimals: 18 },
    rpcUrls: { default: { http: ["http://127.0.0.1:8545"] } },
  });
}

export function chainName(id: number): string {
  return CHAIN_NAMES[id] ?? `chain ${id}`;
}

/**
 * Only the injected connector. wagmi's built-in EIP-6963 discovery adds every installed extension
 * (MetaMask, OKX, Rabby…) with its real name and icon. No WalletConnect, no SDKs, no relay, no project id.
 */
export function makeConfig(chainId: number) {
  const chain = chainFor(chainId);
  const eth = typeof window !== "undefined" ? (window as unknown as { ethereum?: unknown }).ethereum : undefined;
  const transport: Transport =
    chainId === bsc.id
      ? http("https://bsc-dataseed.bnbchain.org")
      : chainId === bscTestnet.id
        ? http("https://data-seed-prebsc-1-s1.bnbchain.org:8545")
        : eth
          ? custom(eth as Parameters<typeof custom>[0])
          : http();
  return createConfig({
    chains: [chain],
    connectors: [injected({ shimDisconnect: true })],
    transports: { [chain.id]: transport } as Record<number, Transport>,
    ssr: true,
  });
}
