import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { AlertCircle, CheckCircle2, KeyRound, Loader2, LogIn } from "lucide-react";
import { checkInviteStatus, type InviteStatusResponse } from "../api/invitesApi";
import { useAuth } from "../auth/useAuth";

/** Poll cadence for the invite status — slow enough to stay under LIMIT_PUBLIC. */
const POLL_INTERVAL_MS = 5000;

const primaryButtonClass =
  "w-full inline-flex items-center justify-center gap-2 px-4 py-2.5 bg-ink text-board text-sm font-bold hover:bg-white/90 disabled:opacity-50 transition-colors";
const secondaryButtonClass =
  "w-full inline-flex items-center justify-center gap-2 border border-line px-4 py-2.5 text-sm font-medium text-ink hover:bg-raised disabled:opacity-50 transition-colors";

/**
 * Invite return path: Pocket ID has no post-signup redirect, so the invited
 * user lands here (via the admin's share link) instead of the raw Pocket ID
 * signup link. The page polls the invite's redemption status and starts the
 * OIDC sign-in automatically once the account exists.
 */
export function WelcomePage() {
  const [params] = useSearchParams();
  const token = params.get("t");
  const navigate = useNavigate();
  const { me, loading: authLoading, login, error: authError } = useAuth();
  const [status, setStatus] = useState<InviteStatusResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [signUpClicked, setSignUpClicked] = useState(false);
  const signingIn = useRef(false);

  // Already signed in — nothing to do here.
  useEffect(() => {
    if (me) navigate("/", { replace: true });
  }, [me, navigate]);

  useEffect(() => {
    if (!token) return;
    let active = true;
    const poll = async () => {
      try {
        const r = await checkInviteStatus(token);
        if (!active) return;
        setStatus(r);
        setError(null);
      } catch (e) {
        if (active)
          setError(e instanceof Error ? e.message : "Could not check the invite.");
      }
    };
    void poll();
    const timer = window.setInterval(() => {
      if (!document.hidden) void poll();
    }, POLL_INTERVAL_MS);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [token]);

  // Account exists → start the OIDC sign-in exactly once.
  useEffect(() => {
    if (status?.status === "redeemed" && !me && !signingIn.current) {
      signingIn.current = true;
      void login();
    }
  }, [status, me, login]);

  function openInviteLink() {
    setSignUpClicked(true);
    if (status?.invite_link) {
      window.open(status.invite_link, "_blank", "noopener");
    }
  }

  if (authLoading && !me) {
    return (
      <div className="min-h-screen bg-board flex items-center justify-center text-ink-dim">
        Loading…
      </div>
    );
  }

  if (me) return null;

  const fatalError = error ?? (token ? null : "No invite token provided.");

  if (fatalError && !status) {
    return (
      <div className="min-h-screen flex items-center justify-center p-6">
        <div className="max-w-sm text-center space-y-4">
          <AlertCircle className="mx-auto text-danger" size={40} />
          <h1 className="text-xl font-bold text-ink">Invite unavailable</h1>
          <p className="text-sm text-danger" role="alert">
            {fatalError}
          </p>
          <button className={secondaryButtonClass} onClick={() => navigate("/")}>
            Go home
          </button>
        </div>
      </div>
    );
  }

  if (!status) {
    return (
      <div className="min-h-screen bg-board flex items-center justify-center gap-2 text-ink-dim">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
        Checking your invite…
      </div>
    );
  }

  const redeemed = status.status === "redeemed";

  return (
    <div className="min-h-screen flex items-center justify-center p-6">
      <div className="max-w-sm w-full space-y-5">
        <div className="text-center space-y-1">
          <h1 className="text-xl font-bold text-ink">Welcome to Miootz</h1>
          <p className="text-sm text-ink-dim">
            Two steps and you&apos;re in — this page updates automatically.
          </p>
        </div>

        <div className="space-y-2">
          <div className="border border-line bg-panel p-4 space-y-3">
            <p className="flex items-center gap-2 text-sm font-semibold text-ink">
              <KeyRound className="h-4 w-4" aria-hidden />
              1. Create your account
            </p>
            <p className="text-xs text-ink-dim">
              Opens the Pocket ID invite in a new tab. Add your name and a
              passkey.
            </p>
            <button
              type="button"
              className={secondaryButtonClass}
              onClick={openInviteLink}
              disabled={!status.invite_link}
            >
              Sign Up
            </button>
          </div>

          <p className="text-center text-xs text-ink-faint">then</p>

          <div className="border border-line bg-panel p-4 space-y-3">
            <p className="flex items-center gap-2 text-sm font-semibold text-ink">
              {redeemed ? (
                <CheckCircle2 className="h-4 w-4 text-team-a" aria-hidden />
              ) : (
                <Loader2 className="h-4 w-4 animate-spin text-ink-faint" aria-hidden />
              )}
              2. Sign in
            </p>
            <p className="text-xs text-ink-dim" role="status">
              {redeemed
                ? "Account ready — signing you in…"
                : status.status === "unknown"
                  ? "Automatic update isn't available right now. Tap Sign in once you've created your account."
                  : "Waiting for you to create your account…"}
            </p>
            <button
              type="button"
              className={primaryButtonClass}
              onClick={() => void login()}
              disabled={redeemed || !signUpClicked}
            >
              <LogIn className="h-4 w-4" aria-hidden />
              Sign in
            </button>
            {authError && (
              <p className="text-xs text-danger" role="alert">
                {authError}
              </p>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}