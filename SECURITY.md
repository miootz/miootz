# Security Policy

Miootz is a **self-hostable stack** (FastAPI API + React frontend + Docker
Compose with Traefik and native passkeys). There is **no hosted service**: we run
our own instances, and anyone can deploy their own. Because of that there is
**no response-time SLA** — we aim to acknowledge reports promptly, but
timelines are best-effort.

## Reporting a Vulnerability

Use **GitHub private vulnerability reporting**:

- Open: <https://github.com/<owner>/miootz/security/advisories/new>
  (Security tab → "Report a vulnerability").

Please do **not** open a public issue for security problems.

## Scope

What we consider in scope:

- **FastAPI backend** (`app/`) — API endpoints, passkey verification,
  sessions, auth middleware, rate limiting, and the SQLite database layer.
- **React frontend** (`frontend/`) — passkey ceremonies, session handling
  and routing.
- **Pocket ID transition** — legacy account verification and enrollment.
- **Web Push / VAPID** — VAPID-signed push delivery (`pywebpush` /
  `py-vapid`). There is no mail server and no SMTP in this stack; if you
  find an issue in push delivery, it belongs to this component.

Out of scope: bugs in upstream dependencies themselves (report those to the
upstream project), and anything requiring physical access to a private,
self-run instance without credentials.

## What to Include in a Report

- **The affected endpoint(s)** or component (e.g.
  `POST /api/...`, passkey enrollment, push subscription endpoint).
- **Version / commit** you tested (git SHA, or release tag if applicable).
- **Steps to reproduce** — a minimal, clear sequence.
- **REDACTED evidence only**: do **not** paste live tokens, JWTs, session
  secrets, VAPID private keys, or API keys into the report. Truncate or
  replace secrets with `<REDACTED>`.
- Impact: what an attacker gains, and under what prerequisites.

## Session security

Native sessions use secure, HttpOnly cookies. Protect against cross-site
requests and script injection. During an enabled Pocket ID transition the
legacy sign-in flow still has its own token-handling constraints.

## Preferred Language

English is fine; just be specific and include repro steps.
