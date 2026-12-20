import { apiFetch, parseApiError } from "../api/client";
import { roomStorageKey } from "../utils/demoRoom";

interface CeremonyOptions {
  challenge_id: string;
  auth_origin?: string | null;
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

// The opener alone owns the invitation, challenge ID and session. The dedicated
// origin only needs the public WebAuthn options and a per-window correlation ID.
function openPasskeyWindow(origin: string, publicKey: CeremonyOptions["publicKey"], register: boolean) {
  return new Promise<unknown>((resolve, reject) => {
    const state = crypto.randomUUID();
    const dialog = document.createElement("dialog");
    dialog.className = "m-auto max-w-sm border border-slate-700 bg-slate-900 p-6 text-slate-100 backdrop:bg-black/70";
    dialog.setAttribute("aria-label", "Continue with your passkey");
    const prompt = document.createElement("p");
    prompt.textContent = `Can't use a passkey here? Continue at ${origin} in a new window.`;
    const open = document.createElement("button");
    open.textContent = "Continue";
    open.className = "mt-4 bg-white px-4 py-3 font-semibold text-slate-900";
    const cancel = document.createElement("button");
    cancel.textContent = "Cancel";
    cancel.className = "ml-4 px-4 py-3";
    dialog.append(prompt, open, cancel);
    document.body.append(dialog);

    let popup: Window | null = null;
    let sent = false;
    const timeout = window.setTimeout(() => fail("Passkey request expired. Try again."), 120000);
    const check = window.setInterval(() => {
      if (popup?.closed) fail();
    }, 500);

    function cleanup() {
      clearTimeout(timeout);
      clearInterval(check);
      window.removeEventListener("message", receive);
      window.removeEventListener("pagehide", cleanup);
      popup?.close();
      dialog.remove();
    }
    function fail(message = "Passkey request cancelled. Try again.") {
      cleanup();
      reject(new Error(message));
    }
    function receive(event: MessageEvent) {
      if (!popup || event.origin !== origin || event.source !== popup) return;
      if (!sent && event.data?.type === "miootz-ready") {
        sent = true;
        popup.postMessage({ type: "miootz-options", publicKey, register, state }, origin);
      } else if (sent && event.data?.type === "miootz-result" && event.data.state === state) {
        if (!event.data.credential) return fail();
        cleanup();
        resolve(event.data.credential);
      }
    }
    open.onclick = () => {
      popup = window.open(origin + "/passkey", "_blank", "popup,width=460,height=560");
      if (!popup) return fail("Allow pop-ups for Miootz and try again.");
      open.hidden = true;
      prompt.textContent = "Complete the passkey request in the other window.";
    };
    dialog.oncancel = cancel.onclick = () => fail();
    window.addEventListener("message", receive);
    window.addEventListener("pagehide", cleanup);
    try {
      dialog.showModal();
    } catch {
      fail("Open Miootz in a browser that supports passkeys.");
    }
  });
}

// Extensions can leave binary fields in toJSON(). Encode them before
// JSON.stringify turns an ArrayBuffer into {} and loses the account ID.
function serializeAssertion(json: AuthenticationResponseJSON, raw?: AuthenticatorAssertionResponse) {
  const response = { ...json.response };
  for (const field of ["userHandle", "authenticatorData", "clientDataJSON", "signature"] as const) {
    const encoded: unknown = response[field];
    if (typeof encoded === "string" && encoded) continue;
    const value: unknown = raw?.[field] ?? encoded;
    if (Object.prototype.toString.call(value) === "[object ArrayBuffer]" || ArrayBuffer.isView(value)) {
      const bytes = ArrayBuffer.isView(value)
        ? new Uint8Array(value.buffer, value.byteOffset, value.byteLength)
        : new Uint8Array(value as ArrayBuffer);
      response[field] = btoa(Array.from(bytes, b => String.fromCharCode(b)).join(""))
        .replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
    } else if (typeof value === "string") {
      response[field] = value;
    } else if (field === "userHandle" && value && typeof value === "object" && !Object.keys(value).length) {
      // No bytes survived serialization. Use the account-bound retry flow.
      delete response.userHandle;
    }
  }
  return { ...json, response };
}

async function ceremony({ publicKey, auth_origin }: CeremonyOptions, register: boolean) {
  try {
    const key = register
      ? await navigator.credentials.create({
          publicKey: PublicKeyCredential.parseCreationOptionsFromJSON(publicKey as PublicKeyCredentialCreationOptionsJSON),
        })
      : await navigator.credentials.get({
          publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(publicKey as PublicKeyCredentialRequestOptionsJSON),
        });
    if (!key) throw new Error("No passkey was selected. Try again.");
    const credential = key as PublicKeyCredential;
    const json = credential.toJSON();
    return register ? json : serializeAssertion(json as AuthenticationResponseJSON, credential.response as AuthenticatorAssertionResponse);
  } catch (error) {
    if (auth_origin && error instanceof DOMException &&
        ["SecurityError", "NotAllowedError", "NotSupportedError"].includes(error.name)) {
      const json = await openPasskeyWindow(auth_origin, publicKey, register);
      return register ? json : serializeAssertion(json as AuthenticationResponseJSON);
    }
    throw error;
  }
}

export async function registerPasskey(token?: string, displayName?: string, migration = false): Promise<void> {
  await prepareWebAuthn();
  const options = await request<CeremonyOptions>(
    "/auth/register/options", "POST", token ? { token } : {}, Boolean(token), migration,
  );
  try {
    const credential = await ceremony(options, true);
    await request("/auth/register/verify", "POST", {
      challenge_id: options.challenge_id,
      credential,
      ...(token ? { token } : {}),
      ...(displayName ? { display_name: displayName } : {}),
    }, Boolean(token), migration);
  } catch (error) {
    throw passkeyError(error);
  }
}

export async function signInWithPasskey(): Promise<void> {
  await prepareWebAuthn();
  let options = await request<CeremonyOptions>("/auth/login/options", "POST", {}, true);
  try {
    for (let attempt = 0; attempt < 2; attempt++) {
      const credential = await ceremony(options, false);
      const result = await request<{ ok: boolean; retry?: CeremonyOptions }>("/auth/login/verify", "POST", {
        challenge_id: options.challenge_id,
        credential,
      }, true);
      if (result.ok) return;
      if (!result.retry) break;
      options = result.retry;
    }
    throw new Error("Passkey sign-in failed. Try again.");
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
