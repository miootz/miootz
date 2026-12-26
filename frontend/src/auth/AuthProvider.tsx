import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { patchMyProfile, type MeResponse } from '../api/meApi';
import { apiBase } from '../api/client';
import { roomPath, roomStorageKey } from '../utils/demoRoom';
import { startDemoActivity } from '../utils/demoActivity';
import { cacheGet, cachePut, clearCachedData } from '../offline/db';
import { CACHE_PROFILE_ME } from '../offline/cacheKeys';
import { consumeReturnPath } from './returnPath';
import { AuthContext, type AuthState } from './auth-context';
import { processOutbox } from '../offline/outbox';
import { nativeLogout, signInWithPasskey } from './nativePasskeys';

const SESSION_REJECTED = 'Miootz could not verify this sign-in. Please sign in again.';
async function prepareUserCache(userId: number): Promise<void> {
  const ownerKey = roomStorageKey('miootz_cache_owner');
  if (localStorage.getItem(ownerKey) !== String(userId)) {
    await clearCachedData().catch(() => {});
    localStorage.setItem(ownerKey, String(userId));
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<MeResponse | null>(null);
  const [tokens, setTokens] = useState<{ accessToken: string } | null>(() => {
    if (import.meta.env.VITE_DEMO !== '1') {
      localStorage.removeItem(roomStorageKey('miootz_tokens'));
      localStorage.removeItem(roomStorageKey('miootz_id_token'));
      return null;
    }
    try {
      const raw = localStorage.getItem(roomStorageKey('miootz_tokens'));
      return raw ? JSON.parse(raw) as { accessToken: string } : null;
    } catch { return null; }
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const authMode: 'demo' | 'native' = import.meta.env.VITE_DEMO === '1' ? 'demo' : 'native';
  const navigate = useNavigate();
  const initialized = useRef(false);

  const fetchMeWithAuth = useCallback(async (): Promise<MeResponse | null> => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8_000);
    const response = await fetch(`${apiBase()}/me`, {
      headers: { Accept: 'application/json', ...(tokens?.accessToken ? { Authorization: `Bearer ${tokens.accessToken}` } : {}) },
      signal: controller.signal,
    }).finally(() => clearTimeout(timer));
    if (response.status === 401) return null;
    if (!response.ok) {
      const body = await response.json().catch(() => ({})) as { detail?: string };
      throw new Error(body.detail || `HTTP ${response.status}`);
    }
    return response.json() as Promise<MeResponse>;
  }, [tokens]);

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
      setTokens(null);
      if (import.meta.env.VITE_DEMO === '1') localStorage.removeItem(roomStorageKey('miootz_tokens'));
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
      const data = await fetchMeWithAuth();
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
  }, [fetchMeWithAuth]);

  const activateNative = useCallback(async () => {
    const data = await fetchMeWithAuth();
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

  const logout = useCallback(async () => {
    if (import.meta.env.VITE_DEMO !== '1') {
      let pushEndpoint: string | undefined;
      try {
        const registration = await navigator.serviceWorker?.getRegistration();
        pushEndpoint = (await registration?.pushManager?.getSubscription())?.endpoint;
      } catch {
        // Session sign-out must still work when push is unavailable.
      }
      await nativeLogout(pushEndpoint);
    }
    if (import.meta.env.VITE_DEMO === '1') localStorage.removeItem(roomStorageKey('miootz_tokens'));
    setTokens(null);
    setMe(null);
    setError(null);
    await clearCachedData().catch(() => {});
    localStorage.removeItem(roomStorageKey('miootz_cache_owner'));
    if (import.meta.env.VITE_DEMO === '1') window.location.replace(roomPath('/api/demo'));
  }, []);

  useEffect(() => {
    if (initialized.current) return;
    initialized.current = true;
    const init = async () => {
      try {
        const data = await fetchMeWithAuth();
        if (data) await prepareUserCache(data.user.id);
        setMe(data);
        if (!data) {
          const key = roomStorageKey('miootz_after_logout');
          const pending = sessionStorage.getItem(key);
          sessionStorage.removeItem(key);
          if (pending?.startsWith('/welcome#t=')) void navigate(pending, { replace: true });
        }
        if (!data) {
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
  }, [navigate, fetchMeWithAuth]);

  const value = useMemo(
    () => ({ me, loading, error, tokens, authMode, refresh, savePosition, login, activateNative, logout }),
    [me, loading, error, tokens, authMode, refresh, savePosition, login, activateNative, logout],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
