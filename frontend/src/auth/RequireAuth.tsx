import { useEffect, useRef, useState } from 'react';
import { Outlet } from 'react-router-dom';
import { KeyRound, LogIn, RefreshCw } from 'lucide-react';
import { useAuth } from './useAuth';
import { registerPasskey } from './nativePasskeys';
import { AppSplash } from '../components/AppSplash';
import { BrandWordmark } from '../components/BrandWordmark';
import { roomStorageKey } from '../utils/demoRoom';

const RETURN_PATH_KEY = roomStorageKey('miootz_return_path');
const MIGRATION_READY_KEY = roomStorageKey('miootz_migration_ready');

export function RequireAuth() {
  const { me, loading, error, refresh, login, loginLegacy, activateNative, authMode, tokens } = useAuth();
  const redirectingRef = useRef(false);
  const [busy, setBusy] = useState(false);
  const [setupError, setSetupError] = useState<string | null>(null);
  const migrating = Boolean(me && tokens && authMode === 'transition');
  const migrationReady = sessionStorage.getItem(MIGRATION_READY_KEY) === '1';

  useEffect(() => {
    if (loading || me) return;
    if (!sessionStorage.getItem(RETURN_PATH_KEY)) {
      sessionStorage.setItem(RETURN_PATH_KEY, window.location.pathname + window.location.search + window.location.hash);
    }
    if (authMode === 'demo' && !error && !redirectingRef.current) {
      redirectingRef.current = true;
      void login();
    }
  }, [loading, me, error, login, authMode]);

  async function signIn() {
    setBusy(true);
    try {
      await login();
    } finally {
      setBusy(false);
    }
  }

  async function finishMigration() {
    setBusy(true);
    setSetupError(null);
    try {
      await registerPasskey(undefined, undefined, true);
      await activateNative?.();
    } catch (e) {
      setSetupError(e instanceof Error ? e.message : 'Could not create passkey.');
    } finally {
      setBusy(false);
    }
  }

  if (loading || (authMode === 'demo' && !me && !error)) {
    return <AppSplash status={loading ? 'Checking sign-in…' : 'Opening demo…'} />;
  }

  if (!me || migrating) {
    return (
      <main className="grid min-h-screen place-items-center bg-board p-6 text-ink">
        <section className="w-full max-w-sm space-y-6 border border-line bg-panel p-6 sm:p-8">
          <BrandWordmark />
          <div className="space-y-2">
            <h1 className="text-xl font-bold">{migrating ? 'Set up your passkey' : 'Sign in to Miootz'}</h1>
            {migrating && <p className="text-sm text-ink-dim">Create a Miootz passkey to continue.</p>}
          </div>
          {(setupError || error) && <p role="alert" className="text-sm text-danger">{setupError || error}</p>}
          {migrating ? (
            migrationReady ? (
              <div className="space-y-3">
                <button type="button" disabled={busy} onClick={() => void finishMigration()} className="flex min-h-11 w-full items-center justify-center gap-2 bg-ink px-4 py-3 text-sm font-bold text-board disabled:opacity-50">
                  <KeyRound className="h-4 w-4" aria-hidden />
                  {busy ? 'Creating passkey…' : 'Create passkey'}
                </button>
                <button type="button" disabled={busy} onClick={() => void loginLegacy?.()} className="min-h-11 w-full border border-line px-4 py-3 text-sm text-ink-dim hover:bg-raised hover:text-ink disabled:opacity-50">
                  Verify with Pocket ID again
                </button>
              </div>
            ) : (
              <button type="button" onClick={() => void loginLegacy?.()} className="flex min-h-11 w-full items-center justify-center gap-2 bg-ink px-4 py-3 text-sm font-bold text-board">
                <KeyRound className="h-4 w-4" aria-hidden />
                Verify your account
              </button>
            )
          ) : (
            <>
              <button type="button" disabled={busy} onClick={() => void signIn()} className="flex min-h-11 w-full items-center justify-center gap-2 bg-ink px-4 py-3 text-sm font-bold text-board disabled:opacity-50">
                <LogIn className="h-4 w-4" aria-hidden />
                {busy ? "Signing in…" : "Sign in with passkey"}
              </button>
              {authMode === 'transition' && (
                <button type="button" onClick={() => void loginLegacy?.()} className="min-h-11 w-full border border-line px-4 py-3 text-sm font-medium text-ink-dim hover:bg-raised hover:text-ink">
                  Set up using Pocket ID
                </button>
              )}
              {error && <button type="button" onClick={() => void refresh()} className="flex min-h-11 w-full items-center justify-center gap-2 border border-line text-sm text-ink-dim"><RefreshCw className="h-4 w-4" aria-hidden />Try again</button>}
            </>
          )}
        </section>
      </main>
    );
  }
  return <Outlet />;
}
