import { apiFetch, parseApiError } from './client';

export type InviteStatus = 'pending' | 'redeemed' | 'unknown';

export interface InviteStatusResponse {
  status: InviteStatus;
  /** Pocket ID signup link for the invited user. */
  invite_link: string;
}

/**
 * Public redemption check for the welcome page (no auth — the invite token
 * is the capability). `unknown` means Pocket ID could not be reached or the
 * token was not found in its list; the caller should degrade to manual sign-in.
 */
export async function checkInviteStatus(
  token: string,
): Promise<InviteStatusResponse> {
  const r = await apiFetch(`/invites/status?token=${encodeURIComponent(token)}`, {
    skipAuth: true,
  });
  if (!r.ok) throw new Error(await parseApiError(r));
  return r.json();
}