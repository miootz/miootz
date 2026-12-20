import { useEffect, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { AlertCircle, KeyRound, Loader2 } from "lucide-react";
import { useAuth } from "../auth/useAuth";
import { previewLink, registerPasskey } from "../auth/nativePasskeys";
import { BrandWordmark } from "../components/BrandWordmark";
import { roomStorageKey } from "../utils/demoRoom";

export function WelcomePage() {
  const [params] = useSearchParams();
  const { hash } = useLocation();
  const token = new URLSearchParams(hash.slice(1)).get("t") ?? params.get("t");
  const navigate = useNavigate();
  const { me, tokens, logout, activateNative, loading: authLoading } = useAuth();
  const [name, setName] = useState("");
  const [purpose, setPurpose] = useState<"invite" | "recovery" | null>(null);
  const [invitedUserId, setInvitedUserId] = useState<number | null>(null);
  const [checking, setChecking] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    if (!token) {
      setError("This link is missing its invitation.");
      setChecking(false);
      return;
    }
    void previewLink(token).then((link) => {
      if (!active) return;
      setName(link.display_name);
      setInvitedUserId(link.user_id);
      setPurpose(link.purpose);
    }).catch((e: unknown) => {
      if (active) setError(e instanceof Error ? e.message : "Could not open this link.");
    }).finally(() => {
      if (active) setChecking(false);
    });
    return () => { active = false; };
  }, [token]);

  async function signOutForLink() {
    setError(null);
    setBusy(true);
    try {
      if (tokens && token) {
        sessionStorage.setItem(roomStorageKey("miootz_after_logout"), `/welcome#t=${encodeURIComponent(token)}`);
      }
      await logout();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not sign out.");
    } finally {
      setBusy(false);
    }
  }

  async function createPasskey() {
    if (!token || !name.trim()) return;
    setError(null);
    setBusy(true);
    try {
      await registerPasskey(token, name.trim());
      await activateNative?.();
      navigate("/", { replace: true });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not create your passkey.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="grid min-h-screen place-items-center bg-board p-6 text-ink">
      <section className="w-full max-w-sm space-y-6 border border-line bg-panel p-6 sm:p-8">
        <BrandWordmark />
        <h1 className="text-xl font-bold">{purpose === "recovery" ? "Recover your account" : "Welcome to Miootz"}</h1>
        {checking || authLoading ? (
          <p role="status" className="flex items-center gap-2 text-sm text-ink-dim">
            <Loader2 className="h-4 w-4 animate-spin motion-reduce:animate-none" aria-hidden /> Checking your link…
          </p>
        ) : purpose && me && invitedUserId !== me.user.id ? (
          <div className="space-y-4">
            <p className="text-sm text-ink-dim">This link belongs to {name}. Sign out of {me.user.display_name || "the current account"} to continue.</p>
            {error && <p role="alert" className="text-sm text-danger">{error}</p>}
            <button type="button" disabled={busy} onClick={() => void signOutForLink()} className="min-h-11 w-full bg-ink px-4 py-3 text-sm font-bold text-board disabled:opacity-50">Sign out to continue</button>
          </div>
        ) : purpose ? (
          <form onSubmit={(event) => { event.preventDefault(); void createPasskey(); }} className="space-y-4">
            <div className="space-y-1">
              <label htmlFor="signup-name" className="text-sm font-medium">Display name</label>
              <input id="signup-name" readOnly={purpose === "recovery"} autoComplete="name" maxLength={100} value={name} onChange={(event) => setName(event.target.value)} required className="min-h-11 w-full border border-line bg-raised px-3 text-ink focus:outline-hidden focus:ring-2 focus:ring-live" />
            </div>
            <p className="text-sm text-ink-dim">Use your device to create a passkey for signing in.</p>
            {purpose === "recovery" && <p className="text-sm text-ink-dim">Your existing passkeys and signed-in sessions will be removed.</p>}
            {error && <p role="alert" className="text-sm text-danger">{error}</p>}
            <button type="submit" disabled={busy || !name.trim()} className="flex min-h-11 w-full items-center justify-center gap-2 bg-ink px-4 py-3 text-sm font-bold text-board disabled:opacity-50">
              <KeyRound className="h-4 w-4" aria-hidden />
              {busy ? "Creating passkey…" : "Create passkey"}
            </button>
          </form>
        ) : (
          <div className="space-y-3">
            <p role="alert" className="flex items-center gap-2 text-sm text-danger"><AlertCircle className="h-4 w-4" aria-hidden />{error}</p>
            <button type="button" onClick={() => navigate("/")} className="min-h-11 w-full border border-line px-4 py-2 text-sm text-ink">Go home</button>
          </div>
        )}
      </section>
    </main>
  );
}
