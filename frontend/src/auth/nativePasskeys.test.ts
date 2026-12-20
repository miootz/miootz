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

it("accepts only the dedicated window's correlated response without sharing enrollment secrets", async () => {
  const origin = "https://auth.test";
  vi.mocked(apiFetch).mockResolvedValueOnce(Response.json({
    challenge_id: "secret", auth_origin: origin, publicKey: { challenge: "value" },
  }));
  create.mockRejectedValueOnce(new DOMException("Unsupported", "SecurityError"));
  const popup = { postMessage: vi.fn(), close: vi.fn() };
  vi.stubGlobal("open", vi.fn().mockReturnValue(popup));
  const show = vi.fn();
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", { configurable: true, value: show });
  try {
    const task = registerPasskey("invite");
    await vi.waitFor(() => expect(show).toHaveBeenCalledOnce());
    document.querySelector<HTMLButtonElement>("dialog button")!.click();
    const send = (data: object, from = origin, source: unknown = popup) => {
      const event = new MessageEvent("message", { origin: from, data });
      Object.defineProperty(event, "source", { value: source });
      window.dispatchEvent(event);
    };
    const ready = { type: "miootz-ready" };
    send(ready, "https://elsewhere.test");
    send(ready, origin, window);
    expect(popup.postMessage).not.toHaveBeenCalled();
    send(ready);
    expect(popup.postMessage).toHaveBeenCalledWith({
      type: "miootz-options", publicKey: { challenge: "value" }, register: true, state: expect.any(String),
    }, origin);
    const result = { type: "miootz-result", credential, state: popup.postMessage.mock.calls[0][0].state };
    send({ ...result, state: "wrong" });
    send(result, "https://elsewhere.test");
    expect(popup.close).not.toHaveBeenCalled();
    send(result);
    await task;
    expect(popup.close).toHaveBeenCalledOnce();
    expect(apiFetch).toHaveBeenLastCalledWith("/auth/register/verify", expect.objectContaining({
      body: JSON.stringify({ challenge_id: "secret", credential, token: "invite" }),
    }));
  } finally {
    Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
  }
});

it("stops a blocked sign-in window without submitting a credential", async () => {
  vi.mocked(apiFetch).mockResolvedValueOnce(Response.json({
    challenge_id: "secret", auth_origin: "https://auth.test", publicKey: { challenge: "value" },
  }));
  get.mockRejectedValueOnce(new DOMException("Unsupported", "SecurityError"));
  vi.stubGlobal("open", vi.fn().mockReturnValue(null));
  const show = function (this: HTMLDialogElement) { this.querySelector("button")!.click(); };
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", { configurable: true, value: show });
  try {
    await expect(signInWithPasskey()).rejects.toThrow("Allow pop-ups");
    expect(apiFetch).toHaveBeenCalledOnce();
    expect(document.querySelector("dialog")).toBeNull();
  } finally {
    Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
  }
});

it.each([true, false])("limits account-bound sign-in to one retry (success %s)", async (success) => {
  const options = { challenge_id: "first", publicKey: { challenge: "one" } };
  const retry = { challenge_id: "second", publicKey: { challenge: "two", allowCredentials: [{ id: "key" }] } };
  vi.mocked(apiFetch)
    .mockResolvedValueOnce(Response.json(options))
    .mockResolvedValueOnce(Response.json({ ok: false, retry }))
    .mockResolvedValueOnce(Response.json(success ? { ok: true } : { ok: false, retry }));
  if (success) await signInWithPasskey();
  else await expect(signInWithPasskey()).rejects.toThrow("Passkey sign-in failed");
  expect(get).toHaveBeenCalledTimes(2);
  expect(get).toHaveBeenLastCalledWith({ publicKey: retry.publicKey });
  expect(apiFetch).toHaveBeenCalledTimes(3);
  expect(apiFetch).toHaveBeenLastCalledWith("/auth/login/verify", expect.objectContaining({
    body: JSON.stringify({ challenge_id: "second", credential }),
  }));
});

it("encodes binary user handles before an extension's JSON result loses them", async () => {
  const userHandle = new Uint8Array([251, 255]).buffer;
  get.mockResolvedValueOnce({
    response: { userHandle },
    toJSON: () => ({ ...credential, response: { userHandle: {}, signature: "signed" } }),
  });
  await signInWithPasskey();
  const body = JSON.parse(String(vi.mocked(apiFetch).mock.calls[1][1]?.body));
  expect(body.credential.response).toEqual({ userHandle: "-_8", signature: "signed" });
});

it("uses the verified retry path for an empty extension handle", async () => {
  const userHandle = {};
  get.mockResolvedValueOnce({ toJSON: () => ({ ...credential, response: { userHandle } }) });
  await signInWithPasskey();
  const body = JSON.parse(String(vi.mocked(apiFetch).mock.calls[1][1]?.body));
  expect(body.credential.response).not.toHaveProperty("userHandle");
});

it("serializes the complete binary assertion before handing it to the API", async () => {
  const response = {
    userHandle: new Uint8Array([0, 1]).buffer,
    authenticatorData: new Uint8Array([2, 255, 254, 1]).subarray(1, 3),
    clientDataJSON: new Uint8Array([123, 125]).buffer,
    signature: new Uint8Array([251, 255]).buffer,
  };
  get.mockResolvedValueOnce({ response, toJSON: () => ({ ...credential, response }) });
  await signInWithPasskey();
  const body = JSON.parse(String(vi.mocked(apiFetch).mock.calls[1][1]?.body));
  expect(body.credential.response).toEqual({
    userHandle: "AAE", authenticatorData: "__4", clientDataJSON: "e30", signature: "-_8",
  });
});
