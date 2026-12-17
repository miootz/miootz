import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import { WelcomePage } from './WelcomePage';
import { useAuth } from '../auth/useAuth';
import { checkInviteStatus } from '../api/invitesApi';

vi.mock('../auth/useAuth');
vi.mock('../api/invitesApi');
const login = vi.fn();
const signedOut = { me: null, loading: false, error: null, tokens: null, login, logout: vi.fn(), refresh: vi.fn(), savePosition: vi.fn() };

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(useAuth).mockReturnValue(signedOut);
});

function openWelcome(search = '?t=tok123') {
  render(<MemoryRouter initialEntries={[`/welcome${search}`]}><Routes><Route path="/welcome" element={<WelcomePage />} /></Routes></MemoryRouter>);
}

it('shows both steps and signs in on demand while pending', async () => {
  vi.mocked(checkInviteStatus).mockResolvedValue({ status: 'pending', invite_link: 'https://auth.test/st/tok123' });
  const openSpy = vi.spyOn(window, 'open').mockReturnValue(null);
  openWelcome();
  const signUp = await screen.findByRole('button', { name: /sign up/i });
  const signIn = screen.getByRole('button', { name: /^sign in$/i });
  // Sign in stays disabled until Sign Up is pressed (polling is the primary path).
  expect(signIn).toBeDisabled();
  fireEvent.click(signUp);
  expect(openSpy).toHaveBeenCalledWith('https://auth.test/st/tok123', '_blank', 'noopener');
  expect(signIn).toBeEnabled();
  fireEvent.click(signIn);
  expect(login).toHaveBeenCalledOnce();
  expect(checkInviteStatus).toHaveBeenCalledWith('tok123');
});

it('signs in automatically once the invite is redeemed', async () => {
  vi.mocked(checkInviteStatus).mockResolvedValue({ status: 'redeemed', invite_link: 'https://auth.test/st/tok123' });
  openWelcome();
  expect(await screen.findByText(/signing you in/i)).toBeInTheDocument();
  await vi.waitFor(() => expect(login).toHaveBeenCalledOnce());
});

it('reports an invalid invite link', async () => {
  vi.mocked(checkInviteStatus).mockRejectedValue(new Error('This invite link is not valid.'));
  openWelcome();
  expect(await screen.findByRole('alert')).toHaveTextContent('This invite link is not valid.');
});