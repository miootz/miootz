import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { apiFetch } from "../api/client";
import { registerPasskey, signInWithPasskey } from "./nativePasskeys";

vi.mock("../api/client", () => ({
  apiFetch: vi.fn(),
  parseApiError: async () => "Request failed",
}));

const credential = { id: "credential", rawId: "credential", response: {}, type: "public-key" };
const create = vi.fn().mockResolvedValue({ toJSON: () => credential });
const get = vi.fn().mockResolvedValue({ toJSON: () => credential });

class FakeCredential {
  static parseCreationOptionsFromJSON(options: unknown) { return options; }
  static parseRequestOptionsFromJSON(options: unknown) { return options; }
  static getClientCapabilities() { return Promise.resolve({}); }
  toJSON() { return credential; }
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("PublicKeyCredential", FakeCredential);
  vi.stubGlobal("navigator", Object.create(navigator, {
    credentials: { value: { create, get }, configurable: true },
  }));
  vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/options")
    ? Response.json({ challenge_id: "challenge", publicKey: { challenge: "value" } })
    : Response.json({ ok: true }));
});

afterEach(() => vi.unstubAllGlobals());

it("sends a fresh ID token only for migration enrollment", async () => {
  localStorage.setItem("miootz_id_token", "signed-id-token");
  await registerPasskey(undefined, undefined, true);
  expect(apiFetch).toHaveBeenNthCalledWith(1, "/auth/register/options", expect.objectContaining({
    headers: { Authorization: "Bearer signed-id-token" },
    body: "{}",
  }));
  expect(apiFetch).toHaveBeenNthCalledWith(2, "/auth/register/verify", expect.objectContaining({
    headers: { Authorization: "Bearer signed-id-token" },
    body: JSON.stringify({ challenge_id: "challenge", credential }),
  }));
});

it("uses the browser passkey response for a native sign-in", async () => {
  await signInWithPasskey();
  expect(get).toHaveBeenCalledOnce();
  expect(apiFetch).toHaveBeenNthCalledWith(2, "/auth/login/verify", expect.objectContaining({
    skipAuth: true,
    body: JSON.stringify({ challenge_id: "challenge", credential }),
  }));
});
