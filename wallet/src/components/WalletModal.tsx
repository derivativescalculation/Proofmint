import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import QRCode from "qrcode";
import { formatUnits } from "viem";
import { useAccount, useConnect, useDisconnect, useSwitchChain, type Connector } from "wagmi";
import { TOKENPOCKET_CHAIN, TRUST_COIN_ID, chainFor, chainName } from "../lib/wagmi";

// ---------------------------------------------------------------------------------------------- helpers
const LAST_KEY = "proofmint.lastWallet";
const lastGet = (): string | null => {
  try {
    return localStorage.getItem(LAST_KEY);
  } catch {
    return null;
  }
};
const lastSet = (key: string) => {
  try {
    localStorage.setItem(LAST_KEY, key);
  } catch {
    /* private mode */
  }
};
const isMobile = () => typeof navigator !== "undefined" && /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
const short = (a?: string | null) => (a ? `${a.slice(0, 6)}…${a.slice(-4)}` : "");
const icon = (id: string) => `wallets/${id}.svg`;

type Identity = { key: string; name: string; icon: string };

/** Names the plain `window.ethereum` provider from its flags. MetaMask last: many wallets also set isMetaMask. */
function injectedIdentity(): Identity {
  const eth = (window as unknown as { ethereum?: Record<string, unknown> }).ethereum ?? {};
  const has = (...flags: string[]) => flags.some((f) => !!eth[f]);
  if (has("isBinance")) return { key: "binance", name: "Binance Wallet", icon: icon("binance") };
  if (has("isTrust", "isTrustWallet")) return { key: "trust", name: "Trust Wallet", icon: icon("trust") };
  if (has("isOkxWallet", "isOKExWallet")) return { key: "okx", name: "OKX Wallet", icon: icon("okx") };
  if (has("isBitKeep", "isBitgetWallet")) return { key: "bitget", name: "Bitget Wallet", icon: icon("bitget") };
  if (has("isTokenPocket")) return { key: "tokenpocket", name: "TokenPocket", icon: icon("tokenpocket") };
  if (has("isSafePal")) return { key: "safepal", name: "SafePal", icon: icon("safepal") };
  if (has("isMetaMask")) return { key: "metamask", name: "MetaMask", icon: icon("metamask") };
  return { key: "browser", name: "Browser wallet", icon: "" };
}

type PhoneWallet = {
  key: string;
  name: string;
  icon: string;
  link?: (url: string) => string;
  scannable: boolean;
  steps?: string;
};

function phoneWallets(chainId: number): PhoneWallet[] {
  const coin = TRUST_COIN_ID[chainId] ?? 20000714;
  return [
    { key: "trust", name: "Trust Wallet", icon: icon("trust"), scannable: true,
      link: (u) => `https://link.trustwallet.com/open_url?coin_id=${coin}&url=${encodeURIComponent(u)}` },
    { key: "metamask", name: "MetaMask", icon: icon("metamask"), scannable: true,
      link: (u) => `https://link.metamask.io/dapp/${u.replace(/^https:\/\//, "")}` },
    { key: "okx", name: "OKX Wallet", icon: icon("okx"), scannable: true,
      link: (u) => `https://web3.okx.com/download?deeplink=${encodeURIComponent(`okx://wallet/dapp/url?dappUrl=${encodeURIComponent(u)}`)}` },
    { key: "tokenpocket", name: "TokenPocket", icon: icon("tokenpocket"), scannable: false,
      link: (u) => `tpdapp://open?params=${encodeURIComponent(JSON.stringify({ url: u, chain: TOKENPOCKET_CHAIN[chainId] ?? "BSC", source: "ProofMint" }))}`,
      steps: "Open TokenPocket → Discover, then paste the link." },
    { key: "binance", name: "Binance Wallet", icon: icon("binance"), scannable: false,
      steps: "Open the Binance app → Wallet (Web3) → Browser, then paste the link." },
    { key: "bitget", name: "Bitget Wallet", icon: icon("bitget"), scannable: false,
      steps: "Open Bitget Wallet → Discover, then paste the link in the search bar." },
    { key: "safepal", name: "SafePal", icon: icon("safepal"), scannable: false, steps: "Open SafePal → Browser, then paste the link." },
  ];
}

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  }
}

// ---------------------------------------------------------------------------------------------- icons
const Logo = () => (
  <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">
    <path d="M12 2 21 7v10l-9 5-9-5V7z" fill="var(--accent)" />
    <path d="M12 7.5 16.5 10v4L12 16.5 7.5 14v-4z" fill="var(--surface)" />
  </svg>
);
const Chevron = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
    <path d="m9 6 6 6-6 6" />
  </svg>
);
const GenericWallet = ({ size }: { size: number }) => (
  <svg width={size} height={size} viewBox="0 0 40 40" aria-hidden="true">
    <rect width="40" height="40" rx="10" fill="var(--surface-2)" />
    <rect x="9" y="12" width="22" height="16" rx="3" fill="none" stroke="var(--muted)" strokeWidth="2" />
    <path d="M23 18h8v4h-8a2 2 0 0 1 0-4z" fill="var(--muted)" />
  </svg>
);

function WalletIcon({ src, size = 36 }: { src?: string; size?: number }) {
  const [broken, setBroken] = useState(false);
  if (!src || broken) return <GenericWallet size={size} />;
  return <img className="wm-icon" src={src} width={size} height={size} alt="" onError={() => setBroken(true)} />;
}

/** Deterministic gradient avatar for an address. */
function Avatar({ address, size = 56 }: { address: string; size?: number }) {
  const h1 = parseInt(address.slice(2, 6), 16) % 360;
  const h2 = (h1 + 40 + (parseInt(address.slice(6, 8), 16) % 120)) % 360;
  return (
    <span className="wm-avatar" style={{ width: size, height: size, background: `linear-gradient(135deg, hsl(${h1} 70% 55%), hsl(${h2} 70% 40%))` }} />
  );
}

// ---------------------------------------------------------------------------------------------- shell
function Sheet({ title, onBack, onClose, children }: { title: string; onBack?: () => void; onClose: () => void; children: ReactNode }) {
  const sheet = useRef<HTMLDivElement>(null);
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const prev = document.body.style.overflow;
    const opener = document.activeElement as HTMLElement | null;
    document.body.style.overflow = "hidden";
    const focusables = () =>
      Array.from(sheet.current?.querySelectorAll<HTMLElement>('button, a[href], input, [tabindex]:not([tabindex="-1"])') || []).filter((el) => !el.hasAttribute("disabled"));
    // Move focus into the dialog and keep Tab inside it while it is open.
    (focusables()[0] || sheet.current)?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") return close.current();
      if (e.key !== "Tab") return;
      const els = focusables();
      if (!els.length) return;
      const first = els[0], last = els[els.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      else if (!sheet.current?.contains(document.activeElement)) { e.preventDefault(); first.focus(); }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      document.body.style.overflow = prev;
      window.removeEventListener("keydown", onKey);
      opener?.focus?.();
    };
  }, []);
  // Portal to <body>: a header with backdrop-filter would otherwise trap this position:fixed layer.
  return createPortal(
    <div className="wm-overlay" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="wm-sheet" role="dialog" aria-modal="true" aria-labelledby="wm-title" ref={sheet} tabIndex={-1}>
        <div className="wm-head">
          {onBack ? (
            <button className="wm-iconbtn" onClick={onBack} aria-label="Back">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="m15 6-6 6 6 6" /></svg>
            </button>
          ) : (
            <span className="wm-logo"><Logo /></span>
          )}
          <h2 id="wm-title">{title}</h2>
          <button className="wm-iconbtn" onClick={onClose} aria-label="Close">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M6 6l12 12M18 6 6 18" /></svg>
          </button>
        </div>
        <div className="wm-body">{children}</div>
      </div>
    </div>,
    document.body,
  );
}

// ---------------------------------------------------------------------------------------------- views
type Row = { key: string; name: string; icon: string; connector: Connector };
type View =
  | { kind: "connect" }
  | { kind: "connecting"; row: Row; error: string | null }
  | { kind: "qr"; wallet: PhoneWallet }
  | { kind: "steps"; wallet: PhoneWallet }
  | { kind: "account" };

function ConnectView({ chainId, onPick, onPhone }: { chainId: number; onPick: (r: Row) => void; onPhone: (w: PhoneWallet) => void }) {
  const { connectors } = useConnect();
  const mobile = isMobile();
  const last = lastGet();
  const rows = useMemo<Row[]>(() => {
    // EIP-6963 announcements only; never SDK or WalletConnect-style connectors.
    const announced = connectors.filter((c) => c.type === "injected" && c.id !== "injected");
    let list: Row[] = announced.map((c) => ({ key: c.id, name: c.name, icon: c.icon ?? "", connector: c }));
    const eth = (window as unknown as { ethereum?: unknown }).ethereum;
    if (!list.length && eth) {
      const plain = connectors.find((c) => c.id === "injected");
      if (plain) list = [{ ...injectedIdentity(), connector: plain }];
    }
    return list.sort((a, b) => Number(b.key === last) - Number(a.key === last));
  }, [connectors, last]);
  const url = window.location.href;

  return (
    <>
      {rows.length > 0 && (
        <section className="wm-section">
          <h3>On this device</h3>
          {rows.map((r) => (
            <button key={r.key} className="wm-row" onClick={() => onPick(r)}>
              <WalletIcon src={r.icon} />
              <span className="wm-name">{r.name}</span>
              <span className="wm-tag wm-tag-ok">{r.key === last ? "Last used" : "Detected"}</span>
              <Chevron />
            </button>
          ))}
        </section>
      )}
      {!mobile && rows.length === 0 && (
        <p className="wm-hint">
          No browser wallet found. Scan with your phone instead.{" "}
          <a href="https://metamask.io/download/" target="_blank" rel="noopener">Install MetaMask</a> ·{" "}
          <a href="https://web3.okx.com/download" target="_blank" rel="noopener">Install OKX Wallet</a>
        </p>
      )}
      <section className="wm-section">
        <h3>{mobile ? "Open in your wallet app" : "Use a phone wallet"}</h3>
        {phoneWallets(chainId).map((w) =>
          mobile && w.link ? (
            <a key={w.key} className="wm-row" href={w.link(url)} onClick={() => lastSet(w.key)}>
              <WalletIcon src={w.icon} />
              <span className="wm-name">{w.name}</span>
              <Chevron />
            </a>
          ) : (
            <button key={w.key} className="wm-row" onClick={() => onPhone(w)}>
              <WalletIcon src={w.icon} />
              <span className="wm-name">{w.name}</span>
              {!mobile && w.scannable && <span className="wm-tag">QR</span>}
              <Chevron />
            </button>
          ),
        )}
      </section>
      <p className="wm-foot">Your keys stay in your wallet. Connecting only shares your address; every transaction asks you first.</p>
    </>
  );
}

function QrView({ wallet }: { wallet: PhoneWallet }) {
  const [svg, setSvg] = useState("");
  const link = wallet.link!(window.location.href);
  useEffect(() => {
    let live = true;
    QRCode.toString(link, { type: "svg", errorCorrectionLevel: "H", margin: 1, color: { dark: "#0b0e10", light: "#ffffff" } })
      .then((s) => live && setSvg(s))
      .catch(() => live && setSvg(""));
    return () => {
      live = false;
    };
  }, [link]);
  return (
    <div className="wm-center">
      <div className="wm-qr" data-link={link}>
        <div className="wm-qr-code" dangerouslySetInnerHTML={{ __html: svg }} />
        <span className="wm-qr-logo"><WalletIcon src={wallet.icon} size={44} /></span>
      </div>
      <p className="wm-lead">Scan with your phone camera. It opens this page inside {wallet.name}, ready to connect.</p>
    </div>
  );
}

function StepsView({ wallet }: { wallet: PhoneWallet }) {
  const url = window.location.href;
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    if (await copyText(url)) {
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    }
  };
  return (
    <div>
      <div className="wm-wallet-hero">
        <WalletIcon src={wallet.icon} size={48} />
        <strong>{wallet.name}</strong>
      </div>
      <ol className="wm-steps">
        <li>Copy the link below.</li>
        <li>{wallet.steps}</li>
        <li>Tap Connect on the page that opens.</li>
      </ol>
      <div className="wm-copy">
        <code title={url}>{url}</code>
        <button className={`btn sm ${copied ? "" : "primary"}`} onClick={copy}>{copied ? "Copied" : "Copy"}</button>
      </div>
    </div>
  );
}

function ConnectingView({ row, error, onRetry }: { row: Row; error: string | null; onRetry: () => void }) {
  return (
    <div className="wm-center">
      <span className={`wm-pulse ${error ? "wm-pulse-off" : ""}`}><WalletIcon src={row.icon} size={64} /></span>
      {error ? (
        <>
          <p className="wm-title-sm">{error}</p>
          <button className="btn primary" onClick={onRetry}>Try again</button>
        </>
      ) : (
        <>
          <p className="wm-title-sm">Confirm in {row.name}</p>
          <p className="wm-lead">A request is waiting in your wallet.</p>
        </>
      )}
    </div>
  );
}

function AccountView({ chainId, onDone }: { chainId: number; onDone: () => void }) {
  const { address, connector } = useAccount();
  const { disconnect } = useDisconnect();
  const [copied, setCopied] = useState(false);
  const [bal, setBal] = useState<string | null>(null);
  const chain = useMemo(() => chainFor(chainId), [chainId]);
  // Native balance read through the connected wallet itself: no third-party RPC, no CORS.
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const provider = (await connector?.getProvider()) as { request: (a: { method: string; params: unknown[] }) => Promise<string> };
        const hex = await provider.request({ method: "eth_getBalance", params: [address, "latest"] });
        const v = Number(formatUnits(BigInt(hex), chain.nativeCurrency.decimals));
        if (live) setBal(`${v.toLocaleString("en-US", { maximumFractionDigits: 4 })} ${chain.nativeCurrency.symbol}`);
      } catch {
        if (live) setBal("—");
      }
    })();
    return () => {
      live = false;
    };
  }, [address, connector, chain]);
  if (!address) return null;
  const explorer = chain.blockExplorers?.default.url;
  return (
    <div className="wm-center">
      {connector?.icon ? <WalletIcon src={connector.icon} size={56} /> : <Avatar address={address} />}
      <p className="wm-title-sm mono" title={address}>{short(address)}</p>
      <p className="wm-lead">
        {bal ?? "…"}
        {connector?.name && connector.id !== "injected" ? ` · ${connector.name}` : ""}
      </p>
      <div className="wm-actions">
        <button className="btn" onClick={async () => { if (await copyText(address)) { setCopied(true); setTimeout(() => setCopied(false), 1600); } }}>
          {copied ? "Copied" : "Copy address"}
        </button>
        {explorer && (
          <a className="btn" href={`${explorer}/address/${address}`} target="_blank" rel="noopener">View on explorer</a>
        )}
        <button className="btn wm-danger" onClick={() => { disconnect(); onDone(); }}>Disconnect</button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------- modal + button
let externalOpen: (() => void) | null = null;
/** Opens the modal from outside React (web/app.js). */
export function openWalletModal() {
  externalOpen?.();
}

export function WalletModal({ chainId, view, setView, onClose }: { chainId: number; view: View; setView: (v: View) => void; onClose: () => void }) {
  const { connectAsync } = useConnect();
  const start = useCallback(
    async (row: Row) => {
      setView({ kind: "connecting", row, error: null });
      try {
        await connectAsync({ connector: row.connector, chainId });
        lastSet(row.key);
        onClose();
      } catch (e) {
        const msg = String((e as { shortMessage?: string; message?: string })?.shortMessage ?? (e as Error)?.message ?? e);
        setView({ kind: "connecting", row, error: /reject|denied|cancel/i.test(msg) ? "Request declined in the wallet." : "Couldn't connect. Unlock your wallet and try again." });
      }
    },
    [connectAsync, chainId, onClose, setView],
  );
  const back = () => setView({ kind: "connect" });
  if (view.kind === "account") return <Sheet title="Account" onClose={onClose}><AccountView chainId={chainId} onDone={onClose} /></Sheet>;
  if (view.kind === "connecting")
    return (
      <Sheet title={view.error ? "Not connected" : "Connecting"} onBack={back} onClose={onClose}>
        <ConnectingView row={view.row} error={view.error} onRetry={() => start(view.row)} />
      </Sheet>
    );
  if (view.kind === "qr") return <Sheet title={view.wallet.name} onBack={back} onClose={onClose}><QrView wallet={view.wallet} /></Sheet>;
  if (view.kind === "steps") return <Sheet title={`Open in ${view.wallet.name}`} onBack={back} onClose={onClose}><StepsView wallet={view.wallet} /></Sheet>;
  return (
    <Sheet title="Connect wallet" onClose={onClose}>
      <ConnectView chainId={chainId} onPick={start} onPhone={(w) => setView(!isMobile() && w.scannable ? { kind: "qr", wallet: w } : { kind: "steps", wallet: w })} />
    </Sheet>
  );
}

export function WalletButton({ chainId }: { chainId: number }) {
  const [mounted, setMounted] = useState(false);
  const { address, status, chainId: current, isConnected } = useAccount();
  const { switchChain, isPending: switching } = useSwitchChain();
  const [open, setOpen] = useState(false);
  const [view, setView] = useState<View>({ kind: "connect" });

  useEffect(() => setMounted(true), []);
  useEffect(() => {
    externalOpen = () => {
      setView(isConnected ? { kind: "account" } : { kind: "connect" });
      setOpen(true);
    };
    return () => {
      externalOpen = null;
    };
  }, [isConnected]);
  const close = useCallback(() => {
    setOpen(false);
    window.dispatchEvent(new CustomEvent("proofmint:wallet-modal", { detail: { open: false } }));
  }, []);

  // Same footprint before mount / while reconnecting: no hydration mismatch, no layout jump.
  if (!mounted || status === "reconnecting") {
    return <button className="btn sm wm-trigger" style={{ visibility: "hidden" }} aria-hidden="true" tabIndex={-1}>Connect</button>;
  }
  let trigger: ReactNode;
  if (isConnected && current !== chainId) {
    trigger = (
      <button className="btn sm wm-trigger wm-wrong" disabled={switching} onClick={() => switchChain({ chainId })}>
        Switch to {chainName(chainId)}
      </button>
    );
  } else if (isConnected && address) {
    trigger = (
      <button className="btn sm wm-trigger wm-connected" onClick={() => { setView({ kind: "account" }); setOpen(true); }}>
        <i className="wm-dot" />
        <span className="mono">{`${address.slice(0, 4)}…${address.slice(-4)}`}</span>
      </button>
    );
  } else {
    trigger = <button className="btn primary sm wm-trigger" onClick={() => { setView({ kind: "connect" }); setOpen(true); }}>Connect</button>;
  }
  return (
    <>
      {trigger}
      {open && <WalletModal chainId={chainId} view={view} setView={setView} onClose={close} />}
    </>
  );
}
