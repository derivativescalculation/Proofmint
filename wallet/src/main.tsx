import { useEffect } from "react";
import { createRoot } from "react-dom/client";
import { useAccount } from "wagmi";
import { makeConfig } from "./lib/wagmi";
import { Providers } from "./components/Providers";
import { WalletButton, openWalletModal } from "./components/WalletModal";

type WalletState = { address: string | null; chainId: number | null; provider: unknown; status: string };
type Api = { open: () => void; state: WalletState | null };

// The rest of the site (web/app.js) signs through whatever wallet this modal connected.
const api: Api = { open: openWalletModal, state: null };
(window as unknown as { ProofMintWallet: Api }).ProofMintWallet = api;

function Bridge() {
  const { address, chainId, connector, status } = useAccount();
  useEffect(() => {
    let live = true;
    // Debounced: wagmi reports "disconnected" for a moment before its automatic reconnect starts;
    // only settled states reach the page.
    const timer = setTimeout(async () => {
      const provider = address && connector ? await connector.getProvider().catch(() => null) : null;
      if (!live) return;
      api.state = { address: address ?? null, chainId: chainId ?? null, provider, status };
      window.dispatchEvent(new CustomEvent("proofmint:wallet", { detail: api.state }));
    }, 250);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [address, chainId, connector, status]);
  return null;
}

async function boot() {
  const root = document.getElementById("wallet-root");
  if (!root) return;
  let chainId = 56;
  try {
    chainId = Number((await (await fetch("/api/config")).json()).chainId) || 56;
  } catch {
    /* default to BNB Chain */
  }
  createRoot(root).render(
    <Providers config={makeConfig(chainId)}>
      <WalletButton chainId={chainId} />
      <Bridge />
    </Providers>,
  );
}

boot();
