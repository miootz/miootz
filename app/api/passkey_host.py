"""Public, sessionless endpoints on the retained WebAuthn host."""

import json
import secrets
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.core.config import settings
from app.services.native_auth import relying_party

router = APIRouter(include_in_schema=False)


def _app_origin(request: Request) -> str:
    auth = settings.WEBAUTHN_AUTH_ORIGIN
    if not auth or request.headers.get("host") != urlsplit(auth).netloc:
        raise HTTPException(404)
    return relying_party()[1]


@router.get("/.well-known/webauthn")
async def related_origins(request: Request):
    return {"origins": [_app_origin(request)]}


@router.get("/passkey")
async def passkey_window(request: Request):
    origin = json.dumps(_app_origin(request)).replace("<", "\\u003c")
    nonce = secrets.token_urlsafe(24)
    return HTMLResponse(
        _PAGE.replace("__NONCE__", nonce).replace("__APP__", origin),
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": (
                "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; "
                f"form-action 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'"
            ),
        },
    )


# No app scripts, cookies, invitation tokens or session exchange on this host.
_PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Miootz passkey</title>
<style nonce="__NONCE__">
body{background:#0c121f;color:#f8fafc;font:1rem system-ui;text-align:center;padding:12vh 1rem}
button{background:#f8fafc;color:#101826;font:inherit;font-weight:bold;padding:1rem 2rem;border:0}
</style>
<h1>Miootz</h1><p id="status">Start from the Miootz app to continue.</p>
<button hidden></button>
<script nonce="__NONCE__">
const app = __APP__, parentWindow = window.opener;
const button = document.querySelector("button"), message = document.querySelector("#status");
const decode = s => Uint8Array.from(atob(s.replaceAll("-", "+").replaceAll("_", "/")), c => c.charCodeAt(0));
const encode = b => btoa(String.fromCharCode(...new Uint8Array(b)))
  .replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
function serialize(key) {
  if (key.toJSON) return key.toJSON();
  const response = {};
  for (const field of ["clientDataJSON", "attestationObject", "authenticatorData", "signature", "userHandle"]) {
    if (key.response[field]) response[field] = encode(key.response[field]);
  }
  return {id:key.id, type:key.type, rawId:encode(key.rawId), response,
    clientExtensionResults:key.getClientExtensionResults()};
}
function receive(event) {
  if (event.origin !== app || event.source !== parentWindow || event.data?.type !== "miootz-options") return;
  window.removeEventListener("message", receive);
  const {state, publicKey, register} = event.data;
  message.textContent = "Continue with your passkey for " + app;
  button.textContent = register ? "Create passkey" : "Sign in with passkey";
  button.hidden = false;
  button.onclick = async () => {
    button.disabled = true;
    try {
      publicKey.challenge = decode(publicKey.challenge);
      if (register) publicKey.user.id = decode(publicKey.user.id);
      for (const item of publicKey.excludeCredentials || publicKey.allowCredentials || []) item.id = decode(item.id);
      const key = register ? await navigator.credentials.create({publicKey}) : await navigator.credentials.get({publicKey});
      parentWindow.postMessage({type:"miootz-result", state, credential:serialize(key)}, app);
      message.textContent = "Return to Miootz.";
    } catch {
      parentWindow.postMessage({type:"miootz-result", state, error:true}, app);
      message.textContent = "Return to Miootz and try again.";
    }
  };
}
if (parentWindow) {
  window.addEventListener("message", receive);
  parentWindow.postMessage({type:"miootz-ready"}, app);
}
</script></html>"""
