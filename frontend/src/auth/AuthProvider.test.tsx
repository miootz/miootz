import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { AuthProvider } from './AuthProvider';
import { RequireAuth } from './RequireAuth';

vi.mock('../offline/db', () => ({ cacheGet: vi.fn().mockResolvedValue(undefined), cachePut: vi.fn().mockResolvedValue(undefined), clearCachedData: vi.fn().mockResolvedValue(undefined) }));
vi.mock('../offline/outbox', () => ({ processOutbox: vi.fn().mockResolvedValue(undefined) }));
afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); localStorage.clear(); sessionStorage.clear(); window.history.replaceState({}, '', '/'); });
function openApp() {
  render(<MemoryRouter initialEntries={['/']}><AuthProvider><Routes><Route element={<RequireAuth />}><Route path="/" element={<h1>Signed in</h1>} /></Route></Routes></AuthProvider></MemoryRouter>);
}
it('uses the native session and discards old stored credentials', async () => {
  vi.stubEnv('VITE_DEMO', '0');
  localStorage.setItem('miootz_tokens', JSON.stringify({ accessToken: 'stale' }));
  localStorage.setItem('miootz_id_token', 'stale');
  const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 401 }));
  vi.stubGlobal('fetch', fetchMock);
  openApp();
  expect(await screen.findByRole('button', { name: 'Sign in with passkey' })).toBeVisible();
  expect(fetchMock).toHaveBeenCalledWith('/api/me', expect.objectContaining({ headers: { Accept: 'application/json' } }));
  expect(localStorage.getItem('miootz_tokens')).toBeNull();
  expect(localStorage.getItem('miootz_id_token')).toBeNull();
});
it('uses the room token for demo sessions', async () => {
  vi.stubEnv('VITE_DEMO', '1');
  window.history.replaceState({}, '', '/squad/');
  localStorage.setItem('miootz_tokens:/squad', JSON.stringify({ accessToken: 'demo-token' }));
  const fetchMock = vi.fn().mockResolvedValue(Response.json({ user: { id: 1, is_guest: false }, is_admin: false }));
  vi.stubGlobal('fetch', fetchMock);
  openApp();
  expect(await screen.findByRole('heading', { name: 'Signed in' })).toBeVisible();
  expect(fetchMock).toHaveBeenCalledWith('/squad/api/me', expect.objectContaining({ headers: { Accept: 'application/json', Authorization: 'Bearer demo-token' } }));
});
