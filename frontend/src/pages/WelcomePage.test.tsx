import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import { WelcomePage } from './WelcomePage';
import { useAuth } from '../auth/useAuth';
import { previewLink, registerPasskey } from '../auth/nativePasskeys';

vi.mock('../auth/useAuth');
vi.mock('../auth/nativePasskeys');
const activateNative = vi.fn().mockResolvedValue(undefined);
const signedOut = { me: null, loading: false, error: null, tokens: null, login: vi.fn(), logout: vi.fn(), refresh: vi.fn(), savePosition: vi.fn(), activateNative };

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(useAuth).mockReturnValue(signedOut);
  vi.mocked(registerPasskey).mockResolvedValue(undefined);
});

function openWelcome(path = '/welcome#t=tok123') {
  render(<MemoryRouter initialEntries={[path]}><Routes><Route path="/welcome" element={<WelcomePage />} /><Route path="/" element={<h1>Home</h1>} /></Routes></MemoryRouter>);
}

it('registers the invited player using the private fragment token', async () => {
  vi.mocked(previewLink).mockResolvedValue({ user_id: 1, purpose: 'invite', display_name: 'Alex' });
  openWelcome();
  const name = await screen.findByLabelText('Display name');
  fireEvent.change(name, { target: { value: 'Alex D' } });
  fireEvent.click(screen.getByRole('button', { name: 'Create passkey' }));
  await waitFor(() => expect(registerPasskey).toHaveBeenCalledWith('tok123', 'Alex D'));
  expect(activateNative).toHaveBeenCalledOnce();
  expect(await screen.findByRole('heading', { name: 'Home' })).toBeInTheDocument();
});

it('describes recovery and keeps the existing display name', async () => {
  vi.mocked(previewLink).mockResolvedValue({ user_id: 1, purpose: 'recovery', display_name: 'Alex' });
  openWelcome('/welcome?t=tok123');
  expect(await screen.findByText(/existing passkeys and signed-in sessions/)).toBeInTheDocument();
  expect(screen.getByLabelText('Display name')).toHaveAttribute('readonly');
});

it('reports an invalid invite link', async () => {
  vi.mocked(previewLink).mockRejectedValue(new Error('This link is invalid or expired.'));
  openWelcome();
  expect(await screen.findByRole('alert')).toHaveTextContent('This link is invalid or expired.');
});

it('requires a different signed-in player to sign out before opening the link', async () => {
  vi.mocked(useAuth).mockReturnValue({
    ...signedOut,
    me: { user: { id: 2, display_name: "Blair", pocket_id_sub: null, is_admin: false }, is_admin: false, auth_groups: [] },
  });
  vi.mocked(previewLink).mockResolvedValue({ user_id: 1, purpose: "invite", display_name: "Alex" });
  openWelcome();
  expect(await screen.findByText(/This link belongs to Alex/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Create passkey" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Sign out to continue" }));
  await waitFor(() => expect(signedOut.logout).toHaveBeenCalledOnce());
});
