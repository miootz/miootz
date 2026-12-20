import { apiFetch, parseApiError } from "../api/client";
import { roomStorageKey } from "../utils/demoRoom";

interface CeremonyOptions {
  challenge_id: string;
  publicKey: PublicKeyCredentialCreationOptionsJSON | PublicKeyCredentialRequestOptionsJSON;
}

export interface Passkey {
  id: number;
  credential_id: string;
  user_handle: string;
  rp_id: string;
  name: string;
  created_at: string;
  last_used_at: string | null;
  backed_up: boolean;
}

export interface AuthSession {
  id: number;
  created_at: string;
  last_active_at: string;
  current: boolean;
}

async function request<T>(path: string, method: string, body?: unknown, publicRequest = false, migration = false): Promise<T> {
  const idToken = migration ? localStorage.getItem(roomStorageKey("miootz_id_token")) : null;
  if (migration && !idToken) throw new Error("Please sign in again to set up your passkey.");
  const response = await apiFetch(path, {
    method,
    skipAuth: publicRequest,
    ...(idToken ? { headers: { Authorization: `Bearer ${idToken}` } } : {}),
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  if (!response.ok) throw new Error(await parseApiError(response));
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

async function prepareWebAuthn(): Promise<void> {
  if (!window.isSecureContext || !window.PublicKeyCredential || !navigator.credentials) {
    throw new Error("Passkeys require HTTPS and a supported browser or device.");
  }
  await import("webauthn-polyfills");
}

function passkeyError(error: unknown): Error {
  if (error instanceof DOMException && error.name === "NotAllowedError") {
    return new Error("Passkey request cancelled or timed out. Try again.");
  }
  return error instanceof Error ? error : new Error("Passkey request failed. Try again.");
}

export async function registerPasskey(token?: string, displayName?: string, migration = false): Promise<void> {
  await prepareWebAuthn();
  const options = await request<CeremonyOptions>(
    "/auth/register/options", "POST", token ? { token } : {}, Boolean(token), migration,
  );
  try {
    const publicKey = PublicKeyCredential.parseCreationOptionsFromJSON(
      options.publicKey as PublicKeyCredentialCreationOptionsJSON,
    );
    const credential = await navigator.credentials.create({ publicKey }) as PublicKeyCredential | null;
    if (!credential) throw new Error("No passkey was created. Try again.");
    await request("/auth/register/verify", "POST", {
      challenge_id: options.challenge_id,
      credential: credential.toJSON(),
      ...(token ? { token } : {}),
      ...(displayName ? { display_name: displayName } : {}),
    }, Boolean(token), migration);
  } catch (error) {
    throw passkeyError(error);
  }
}

export async function signInWithPasskey(): Promise<void> {
  await prepareWebAuthn();
  const options = await request<CeremonyOptions>("/auth/login/options", "POST", {}, true);
  try {
    const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(
      options.publicKey as PublicKeyCredentialRequestOptionsJSON,
    );
    const credential = await navigator.credentials.get({ publicKey }) as PublicKeyCredential | null;
    if (!credential) throw new Error("No passkey was selected. Try again.");
    await request("/auth/login/verify", "POST", {
      challenge_id: options.challenge_id,
      credential: credential.toJSON(),
    }, true);
  } catch (error) {
    throw passkeyError(error);
  }
}

export function previewLink(token: string): Promise<{ user_id: number; display_name: string; purpose: "invite" | "recovery" }> {
  return request("/auth/link/preview", "POST", { token }, true);
}

export function getPasskeys(): Promise<Passkey[]> {
  return request("/auth/passkeys", "GET");
}

export function renamePasskey(id: number, name: string): Promise<void> {
  return request(`/auth/passkeys/${encodeURIComponent(String(id))}`, "PATCH", { name });
}

export function removePasskey(id: number): Promise<void> {
  return request(`/auth/passkeys/${encodeURIComponent(String(id))}`, "DELETE");
}

export function getSessions(): Promise<AuthSession[]> {
  return request("/auth/sessions", "GET");
}

export function removeSession(id: number): Promise<void> {
  return request(`/auth/sessions/${encodeURIComponent(String(id))}`, "DELETE");
}

export function nativeLogout(pushEndpoint?: string): Promise<void> {
  return request("/auth/logout", "POST", pushEndpoint ? { push_endpoint: pushEndpoint } : {});
}

export function getMigrationNonce(): Promise<{ nonce: string }> {
  return request("/auth/migration/nonce", "POST", {}, true);
}

export function createRecoveryLink(userId: number): Promise<{ token: string; invite_link: string; expires_at: string }> {
  return request(`/users/${userId}/recover`, "POST", {});
}
