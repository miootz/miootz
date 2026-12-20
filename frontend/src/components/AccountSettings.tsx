import { useCallback, useEffect, useState } from "react";
import { KeyRound, Plus, Trash2 } from "lucide-react";
import { apiFetch, parseApiError } from "../api/client";
import { patchMyProfile } from "../api/meApi";
import { getPasskeys, getSessions, registerPasskey, removePasskey, removeSession, renamePasskey, signInWithPasskey, type AuthSession, type Passkey } from "../auth/nativePasskeys";
import { useAuth } from "../auth/useAuth";

const button = "inline-flex min-h-11 items-center justify-center gap-2 border border-line px-3 py-2 text-sm text-ink hover:bg-raised disabled:opacity-50";
const field = "min-h-11 w-full border border-line bg-raised px-3 text-sm text-ink focus:outline-hidden focus:ring-2 focus:ring-live";

function validBase64Url(value: string): boolean {
  return value.length > 0 && value.length % 4 !== 1 && /^[A-Za-z0-9_-]+$/.test(value);
}

async function syncPasskeys(keys: Passkey[]): Promise<void> {
  const first = keys[0];
  if (!first || !window.PublicKeyCredential?.signalAllAcceptedCredentials ||
      first.rp_id !== window.location.hostname || !validBase64Url(first.user_handle) ||
      !keys.every((key) => validBase64Url(key.credential_id))) return;
  try {
    await PublicKeyCredential.signalAllAcceptedCredentials({
      rpId: first.rp_id,
      userId: first.user_handle,
      allAcceptedCredentialIds: keys.map((key) => key.credential_id),
    });
  } catch (error) {
    console.warn("Could not sync passkeys with this device.", error);
  }
}

export function AccountSettings() {
  const { me, refresh, authMode } = useAuth();
  const [name, setName] = useState(me?.user.display_name ?? "");
  const [passkeys, setPasskeys] = useState<Passkey[]>([]);
  const [sessions, setSessions] = useState<AuthSession[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    try {
      const [keys, devices] = await Promise.all([getPasskeys(), getSessions()]);
      if (!Array.isArray(keys) || !Array.isArray(devices)) throw new Error("Could not load account settings.");
      setPasskeys(keys);
      setSessions(devices);
      void syncPasskeys(keys);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load account settings.");
    }
  }, []);

  useEffect(() => {
    if (authMode !== "demo") void load();
  }, [authMode, load]);

  async function run(action: () => Promise<void>, success: string) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
      setNotice(success);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not update your account.");
    } finally {
      setBusy(false);
    }
  }

  async function updateAvatar(file: File | null) {
    if (!file) return;
    await run(async () => {
      const response = await apiFetch("/users/me/avatar", {
        method: "PUT",
        headers: { "Content-Type": file.type },
        body: file,
      });
      if (!response.ok) throw new Error(await parseApiError(response));
      await refresh();
    }, "Photo updated.");
  }

  if (authMode === "demo") {
    return <p className="text-sm text-ink-dim">Account settings are unavailable in the demo.</p>;
  }

  return (
    <div className="space-y-6">
      <form className="space-y-3" onSubmit={(event) => {
        event.preventDefault();
        void run(async () => {
          await patchMyProfile({ display_name: name.trim() });
          const first = passkeys[0];
          if (first && first.rp_id === window.location.hostname && typeof window.PublicKeyCredential?.signalCurrentUserDetails === "function" && validBase64Url(first.user_handle)) {
            try {
              await PublicKeyCredential.signalCurrentUserDetails({
                rpId: first.rp_id, userId: first.user_handle,
                name: name.trim(), displayName: name.trim(),
              });
            } catch (error) {
              console.warn("Could not sync account name with this device.", error);
            }
          }
          await refresh();
        }, "Name updated.");
      }}>
        <label htmlFor="account-name" className="block text-sm font-medium">Display name</label>
        <input id="account-name" className={field} value={name} onChange={(event) => setName(event.target.value)} maxLength={100} required />
        <button className={button} disabled={busy || !name.trim()} type="submit">Save name</button>
      </form>

      <div className="space-y-3">
        <label htmlFor="account-avatar" className="block text-sm font-medium">Profile photo</label>
        <input id="account-avatar" type="file" accept="image/jpeg,image/png,image/webp" disabled={busy} className="block w-full text-sm text-ink-dim file:mr-3 file:border-0 file:bg-raised file:px-3 file:py-2 file:text-ink" onChange={(event) => { void updateAvatar(event.target.files?.[0] ?? null); event.target.value = ""; }} />
        {me?.user.avatar_url && (
          <button type="button" className={button} disabled={busy} onClick={() => void run(async () => {
            const response = await apiFetch("/users/me/avatar", { method: "DELETE" });
            if (!response.ok) throw new Error(await parseApiError(response));
            await refresh();
          }, "Photo removed.")}>Remove photo</button>
        )}
      </div>

      <div className="space-y-3 border-t border-line pt-4">
        <h3 className="text-base font-bold">Passkeys</h3>
        {passkeys.length === 0 ? <p className="text-sm text-ink-dim">No passkeys registered.</p> : (
          <ul className="divide-y divide-line border border-line">
            {passkeys.map((key) => (
              <li key={key.id} className="flex flex-wrap items-center gap-2 p-3">
                <div className="flex min-w-0 flex-[1_1_12rem] items-center gap-2">
                  <KeyRound className="h-4 w-4 shrink-0 text-ink-dim" aria-hidden />
                  <span className="min-w-0 text-sm [overflow-wrap:anywhere]">{key.name}</span>
                </div>
                <div className="flex min-w-0 flex-auto flex-wrap gap-2 sm:grow-0">
                  <button type="button" disabled={busy} className={`${button} grow`} onClick={() => {
                    const value = window.prompt("Passkey name", key.name);
                    if (!value?.trim()) return;
                    void run(async () => { await signInWithPasskey(); await renamePasskey(key.id, value.trim()); await load(); }, "Passkey renamed.");
                  }}>Rename</button>
                  <button type="button" disabled={busy || passkeys.length <= 1} className={`${button} grow`} aria-label={`Remove ${key.name}`} onClick={() => {
                    if (!window.confirm(`Remove passkey “${key.name}”?`)) return;
                    void run(async () => { await signInWithPasskey(); await removePasskey(key.id); await load(); }, "Passkey removed.");
                  }}><Trash2 className="h-4 w-4" aria-hidden /> Remove</button>
                </div>
              </li>
            ))}
          </ul>
        )}
        <button type="button" className={button} disabled={busy} onClick={() => void run(async () => {
          await signInWithPasskey();
          await registerPasskey();
          await load();
        }, "Passkey added.")}><Plus className="h-4 w-4" aria-hidden />Add passkey</button>
        <p className="text-xs text-ink-dim">Add another passkey so you can sign in if you lose a device.</p>
      </div>

      <div className="space-y-3 border-t border-line pt-4">
        <h3 className="text-base font-bold">Signed-in sessions</h3>
        <ul className="divide-y divide-line border border-line">
          {sessions.map((session) => (
            <li key={session.id} className="flex items-center gap-2 p-3">
              <span className="flex-1 text-sm">{session.current ? "This session" : `Signed in ${new Date(session.created_at).toLocaleDateString()}`}</span>
              {!session.current && <button type="button" className={button} disabled={busy} onClick={() => void run(async () => {
                await signInWithPasskey();
                await removeSession(session.id);
                await load();
              }, "Session signed out.")}>Sign out</button>}
            </li>
          ))}
        </ul>
      </div>
      {error && <p role="alert" className="text-sm text-danger">{error}</p>}
      {notice && <p role="status" className="text-sm text-team-a">{notice}</p>}
    </div>
  );
}
