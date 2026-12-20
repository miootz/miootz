import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useMatch, useNavigate } from 'react-router-dom';
import { patchMyProfile, type MeResponse } from '../api/meApi';
import { apiBase } from '../api/client';
import { roomPath, roomStorageKey } from '../utils/demoRoom';
import { startDemoActivity } from '../utils/demoActivity';
import { cacheGet, cachePut, clearCachedData } from '../offline/db';
import { CACHE_PROFILE_ME } from '../offline/cacheKeys';
import { consumeReturnPath } from './returnPath';
import { AuthContext, type AuthState } from './auth-context';
import type { OidcTokens } from './pocketIdOidc';
import { authorize, handleCallback, logout as oidcLogout, refreshTokens } from './pocketIdOidc';
import { processOutbox } from '../offline/outbox';
import { getMigrationNonce, nativeLogout, signInWithPasskey } from './nativePasskeys';

const SESSION_REJECTED = 'Miootz could not verify this sign-in. Please sign in again.';
const REFRESH_BUFFER_MS = 60_000;

function loadTokens(): OidcTokens | null {
  try {
    const raw = localStorage.getItem(roomStorageKey('miootz_tokens'));
    return raw ? JSON.parse(raw) as OidcTokens : null;
  } catch {
    return null;
  }
}

function saveTokens(tokens: OidcTokens): void {
  localStorage.setItem(roomStorageKey('miootz_tokens'), JSON.stringify(tokens));
  if (tokens.idToken) localStorage.setItem(roomStorageKey('miootz_id_token'), tokens.idToken);
}

function clearTokens(): void {
  localStorage.removeItem(roomStorageKey('miootz_tokens'));
  localStorage.removeItem(roomStorageKey('miootz_id_token'));
}

export function authHeaders(tokens: OidcTokens | null): Record<string, string> {
  return tokens?.accessToken ? { Authorization: `Bearer ${tokens.accessToken}` } : {};
}

async function prepareUserCache(userId: number): Promise<void> {
  const ownerKey = roomStorageKey('miootz_cache_owner');
  if (localStorage.getItem(ownerKey) !== String(userId)) {
    await clearCachedData().catch(() => {});
    localStorage.setItem(ownerKey, String(userId));
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<MeResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [tokens, setTokens] = useState<OidcTokens | null>(null);
  const [authMode, setAuthMode] = useState<'native' | 'transition' | 'demo'>(
    import.meta.env.VITE_DEMO === '1' ? 'demo' : 'native',
  );
  const isCallback = useMatch('/auth/callback') !== null;
  const navigate = useNavigate();
  const initialized = useRef(false);
  const refreshTimer = useRef<number | null>(null);
  const refreshInFlight = useRef<Promise<OidcTokens | null> | null>(null);
  const tryRefreshRef = useRef<((tokens: OidcTokens) => Promise<OidcTokens | null>) | null>(null);

  const fetchMeWithAuth = useCallback(async (current: OidcTokens | null): Promise<MeResponse | null> => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8_000);
    const response = await fetch(`${apiBase()}/me`, {
      headers: { Accept: 'application/json', ...authHeaders(current) },
      signal: controller.signal,
    }).finally(() => clearTimeout(timer));
    if (response.status === 401) return null;
    if (!response.ok) {
      const body = await response.json().catch(() => ({})) as { detail?: string };
      throw new Error(body.detail || `HTTP ${response.status}`);
    }
    return response.json() as Promise<MeResponse>;
  }, []);

  const scheduleRefresh = useCallback((current: OidcTokens) => {
    if (refreshTimer.current) window.clearTimeout(refreshTimer.current);
    const delay = Math.max(current.expiresAt - Date.now() - REFRESH_BUFFER_MS, 5_000);
    refreshTimer.current = window.setTimeout(() => void tryRefreshRef.current?.(current), delay);
  }, []);

  const tryRefreshTokens = useCallback(async (old: OidcTokens): Promise<OidcTokens | null> => {
    if (refreshInFlight.current) return refreshInFlight.current;
    const pending = (async () => {
      try {
        const updated = await refreshTokens(old.refreshToken);
        setTokens(updated);
        saveTokens(updated);
        scheduleRefresh(updated);
        return updated;
      } catch {
        clearTokens();
        setTokens(null);
        return null;
      } finally {
        refreshInFlight.current = null;
      }
    })();
    refreshInFlight.current = pending;
    return pending;
  }, [scheduleRefresh]);
  tryRefreshRef.current = tryRefreshTokens;

  useEffect(() => () => {
    if (refreshTimer.current) window.clearTimeout(refreshTimer.current);
  }, []);

  useEffect(() => {
    if (!me || !tokens?.accessToken) return;
    return startDemoActivity(tokens.accessToken);
  }, [me, tokens?.accessToken]);

  useEffect(() => {
    if (!me || error) return;
    let cancelled = false;
    const ownerKey = roomStorageKey('miootz_cache_owner');
    const owner = localStorage.getItem(ownerKey);
    void (async () => {
      if (owner && owner !== String(me.user.id)) await clearCachedData();
      if (cancelled) return;
      localStorage.setItem(ownerKey, String(me.user.id));
      await cachePut(CACHE_PROFILE_ME, me);
      if (navigator.onLine) await processOutbox(me.user.id);
    })().catch(() => {});
    const online = () => { void processOutbox(me.user.id); };
    window.addEventListener('online', online);
    return () => { cancelled = true; window.removeEventListener('online', online); };
  }, [me, error]);

  useEffect(() => {
    const expired = () => {
      clearTokens();
      setTokens(null);
      setMe(null);
      setError('Your session expired. Please sign in again.');
      void clearCachedData().catch(() => {});
      localStorage.removeItem(roomStorageKey('miootz_cache_owner'));
    };
    window.addEventListener('miootz-auth-expired', expired);
    return () => window.removeEventListener('miootz-auth-expired', expired);
  }, []);

  const savePosition = useCallback<AuthState['savePosition']>(async (field, value) => {
    if (!me) return;
    await patchMyProfile({ [field]: value });
    setMe((current) => current?.user.id === me.user.id
      ? { ...current, user: { ...current.user, [field]: value } }
      : current);
  }, [me]);

  const refresh = useCallback(async () => {
    setError(null);
    setLoading(true);
    try {
      let current = tokens;
      if (current && Date.now() >= current.expiresAt) current = await tryRefreshTokens(current);
      const data = await fetchMeWithAuth(current);
      if (data) {
        await prepareUserCache(data.user.id);
      } else {
        await clearCachedData().catch(() => {});
        localStorage.removeItem(roomStorageKey('miootz_cache_owner'));
      }
      setMe(data);
    } catch (e) {
      const cached = await cacheGet<MeResponse>(CACHE_PROFILE_ME).catch(() => undefined);
      if (!navigator.onLine && cached?.data) {
        setMe(cached.data);
        setError('Offline — showing saved profile.');
      } else {
        setMe(null);
        setError(e instanceof Error ? e.message : 'Failed to load profile');
      }
    } finally {
      setLoading(false);
    }
  }, [tokens, fetchMeWithAuth, tryRefreshTokens]);

  const activateNative = useCallback(async () => {
    clearTokens();
    sessionStorage.removeItem(roomStorageKey('miootz_migration_ready'));
    setTokens(null);
    if (refreshTimer.current) window.clearTimeout(refreshTimer.current);
    const data = await fetchMeWithAuth(null);
    if (!data) throw new Error(SESSION_REJECTED);
    await prepareUserCache(data.user.id);
    setMe(data);
    setError(null);
  }, [fetchMeWithAuth]);

  const login = useCallback(async () => {
    setError(null);
    if (import.meta.env.VITE_DEMO === '1') {
      window.location.replace(roomPath('/api/demo'));
      return;
    }
    try {
      await signInWithPasskey();
      await activateNative();
      void navigate(consumeReturnPath(), { replace: true });
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to sign in');
    }
  }, [activateNative, navigate]);

  const loginLegacy = useCallback(async () => {
    setError(null);
    try {
      const { nonce } = await getMigrationNonce();
      const returnKey = roomStorageKey('miootz_return_path');
      if (!sessionStorage.getItem(returnKey)) {
        sessionStorage.setItem(returnKey, window.location.pathname + window.location.search + window.location.hash);
      }
      sessionStorage.setItem(roomStorageKey('miootz_migration_ready'), '1');
      await authorize(nonce);
    } catch (e) {
      sessionStorage.removeItem(roomStorageKey('miootz_migration_ready'));
      setError(e instanceof Error ? e.message : 'Failed to start sign-in');
    }
  }, []);

  const logout = useCallback(async () => {
    const currentTokens = tokens;
    if (currentTokens && import.meta.env.VITE_DEMO !== '1') {
      await oidcLogout();
    } else if (import.meta.env.VITE_DEMO !== '1') {
      let pushEndpoint: string | undefined;
      try {
        const registration = await navigator.serviceWorker?.getRegistration();
        pushEndpoint = (await registration?.pushManager?.getSubscription())?.endpoint;
      } catch {
        // Session sign-out must still work when push is unavailable.
      }
      await nativeLogout(pushEndpoint);
    }
    clearTokens();
    setTokens(null);
    setMe(null);
    setError(null);
    await clearCachedData().catch(() => {});
    localStorage.removeItem(roomStorageKey('miootz_cache_owner'));
    if (import.meta.env.VITE_DEMO === '1') window.location.replace(roomPath('/api/demo'));
  }, [tokens]);

  useEffect(() => {
    if (initialized.current) return;
    initialized.current = true;
    const init = async () => {
      let initialMode: 'native' | 'transition' | 'demo' = import.meta.env.VITE_DEMO === '1' ? 'demo' : 'native';
      if (import.meta.env.VITE_DEMO !== '1') {
        try {
          const config = await fetch(`${apiBase()}/auth/config`, { headers: { Accept: 'application/json' } });
          if (config.ok) {
            const body = await config.json() as { auth_mode?: 'native' | 'transition' | 'demo' };
            if (body.auth_mode) {
              initialMode = body.auth_mode;
              setAuthMode(body.auth_mode);
              if (body.auth_mode === 'native') {
                clearTokens();
                sessionStorage.removeItem(roomStorageKey('miootz_migration_ready'));
              }
            }
          }
        } catch { /* The session request reports connectivity errors. */ }
      }
      if (isCallback && initialMode !== 'transition') {
        setLoading(false);
        void navigate('/', { replace: true });
        return;
      }
      if (isCallback) {
        try {
          const newTokens = await handleCallback();
          const data = await fetchMeWithAuth(newTokens);
          if (!data) throw new Error(SESSION_REJECTED);
          await prepareUserCache(data.user.id);
          saveTokens(newTokens);
          setTokens(newTokens);
          setMe(data);
          scheduleRefresh(newTokens);
          void navigate(consumeReturnPath(), { replace: true });
        } catch (e) {
          setError(e instanceof Error ? e.message : 'Authentication failed');
          setMe(null);
        } finally {
          setLoading(false);
        }
        return;
      }

      try {
        let stored = loadTokens();
        if (stored && Date.now() >= stored.expiresAt) stored = await tryRefreshTokens(stored);
        if (stored) {
          setTokens(stored);
          scheduleRefresh(stored);
        }
        const data = await fetchMeWithAuth(stored);
        if (data) await prepareUserCache(data.user.id);
        setMe(data);
        if (!data) {
          const key = roomStorageKey('miootz_after_logout');
          const pending = sessionStorage.getItem(key);
          sessionStorage.removeItem(key);
          if (pending?.startsWith('/welcome#t=')) void navigate(pending, { replace: true });
        }
        if (!data) {
          if (stored) {
            clearTokens();
            setTokens(null);
          }
          await clearCachedData().catch(() => {});
          localStorage.removeItem(roomStorageKey('miootz_cache_owner'));
        }
      } catch (e) {
        const cached = await cacheGet<MeResponse>(CACHE_PROFILE_ME).catch(() => undefined);
        if (!navigator.onLine && cached?.data) {
          setMe(cached.data);
          setError('Offline — showing saved profile.');
        } else {
          setError(e instanceof Error ? e.message : 'Failed to load profile');
        }
      } finally {
        setLoading(false);
      }
    };
    void init();
  }, [isCallback, navigate, fetchMeWithAuth, tryRefreshTokens, scheduleRefresh]);

  const value = useMemo(
    () => ({ me, loading, error, tokens, authMode, refresh, savePosition, login, loginLegacy, activateNative, logout }),
    [me, loading, error, tokens, authMode, refresh, savePosition, login, loginLegacy, activateNative, logout],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
