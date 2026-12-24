import { useEffect, useRef, useState } from 'react';
import { Outlet } from 'react-router-dom';
import { LogIn, RefreshCw } from 'lucide-react';
import { useAuth } from './useAuth';
import { AppSplash } from '../components/AppSplash';
import { BrandWordmark } from '../components/BrandWordmark';
import { roomStorageKey } from '../utils/demoRoom';

const RETURN_PATH_KEY = roomStorageKey('miootz_return_path');

export function RequireAuth() {
  const { me, loading, error, refresh, login, authMode } = useAuth();
  const redirectingRef = useRef(false);
  const [busy, setBusy] = useState(false);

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

  if (loading || (authMode === 'demo' && !me && !error)) {
    return <AppSplash status={loading ? 'Checking sign-in…' : 'Opening demo…'} />;
  }

  if (!me) {
    return (
      <main className="grid min-h-screen place-items-center bg-board p-6 text-ink">
        <section className="w-full max-w-sm space-y-6 border border-line bg-panel p-6 sm:p-8">
          <BrandWordmark />
          <div className="space-y-2">
            <h1 className="text-xl font-bold">Sign in to Miootz</h1>
          </div>
          {error && <p role="alert" className="text-sm text-danger">{error}</p>}
          <button type="button" disabled={busy} onClick={() => void signIn()} className="flex min-h-11 w-full items-center justify-center gap-2 bg-ink px-4 py-3 text-sm font-bold text-board disabled:opacity-50">
            <LogIn className="h-4 w-4" aria-hidden />
            {busy ? "Signing in…" : "Sign in with passkey"}
          </button>
          {error && <button type="button" onClick={() => void refresh()} className="flex min-h-11 w-full items-center justify-center gap-2 border border-line text-sm text-ink-dim"><RefreshCw className="h-4 w-4" aria-hidden />Try again</button>}
        </section>
      </main>
    );
  }
  return <Outlet />;
}
