# Agent Instructions: Miootz

Miootz is a self-hostable sports meetup scheduler with a FastAPI backend,
React SPA, native passkey authentication, SQLite, Traefik and Web Push.

## Architecture

- **Backend** lives in `app/`, with `app/api/main.py` as the entry point.
  SQLAlchemy accesses SQLite through aiosqlite.
- **Authentication** uses WebAuthn passkeys and server-side sessions. Auth
  middleware supplies `request.state.user` and `request.state.is_admin`.
  Preserve default-deny routing, public capability checks, CSRF defenses,
  challenge expiry and single-use semantics.
- **Invitations** link a new credential to an existing player. Admin recovery
  and the local CLI issue time-limited, single-use enrollment links.
- **Migration** can retain the original passkey hostname in native mode with
  the offline `import-passkeys` CLI and `WEBAUTHN_RP_ID` plus
  `WEBAUTHN_AUTH_ORIGIN`. Keep the import ledger private and preserve it
  across recovery and deletion to prevent reimporting revoked credentials.
  Alternatively, temporarily use `AUTH_MODE=transition` and the Compose
  `transition` profile to let linked Pocket ID users enroll a native
  passkey. Pocket ID remains on v2.19.3 during this transition. Do not remove
  its configuration or data until account enrollment and recovery are verified.
- **Frontend** lives in `frontend/` and calls the API same-origin under
  `/api`. The app uses a secure session cookie. Its demo runs separately with
  fictional accounts and isolated data.
- **Notifications** use Web Push (VAPID). `VAPID_SUBJECT` is a contact URI,
  and does not configure mail delivery.

## Developer commands

- Backend dependencies and tests: `uv sync`, `uv run pytest`.
- API: `uv run uvicorn app.api.main:app --reload`.
- Frontend: `cd frontend && npm ci && npm run dev`.
- Frontend checks: `npm run lint`, `npm run test`, `npm run build`.
- Full dev stack: `cp .env.dev.example .env.dev`, configure local TLS, then
  `./scripts/bootstrap.sh --dev --admin-name 'Your Name'`.
- Create or recover admin access through `app.cli_auth`. See
  [INITIAL_SETUP.md](INITIAL_SETUP.md).

## Conventions and operational notes

- Compose interpolates hostnames from the selected env file. Set
  `PUBLIC_APP_URL` to the exact HTTPS browser origin. Passkeys depend on
  its host. The production deployment requires an explicit `AUTH_MODE`.
- SQLite databases live under persistent `data/`, which is gitignored.
  Player avatars are stored in the application database. Back up the entire
  persistent data directory and environment.
- Public fixtures use fictional accounts, venues and schedules. Keep real
  workbooks, database copies and CSV exports outside version control.
- The admin CSV export is for sharing raw data. Never include session tokens,
  challenges, passkey credentials, recovery secrets or push endpoint keys.
- Demo rooms have independent temporary databases and reset after inactivity.
  Their auth adapter must not affect production.
- `.github/workflows/ci.yml` runs tests and a frontend build. A stable GitHub
  release deploys the demo. Production is triggered manually using a release
  tag. Both deploy over SSH and Compose.
- Settings in `app/core/config.py` ignore stale environment variables.
- MIT license. Do not add per-file license headers.

## Key files

| File | Purpose |
| --- | --- |
| `app/api/main.py` | API entry point and middleware setup |
| `app/api/middleware.py` | Request authentication and public-path allowlist |
| `app/api/auth.py` | Passkey, session, invitation and recovery endpoints |
| `app/services/native_auth.py` | WebAuthn and session handling |
| `app/models/auth.py` | Native authentication tables |
| `app/cli_auth.py` | Local administrator bootstrap and recovery |
| `app/api/data_export.py` | Admin-only shareable CSV archive |
| `scripts/import_team_maker.py` | Rerunnable spreadsheet history import |
| `frontend/src/auth/` | Browser authentication and session state |
| `frontend/src/api/client.ts` | Same-origin API requests |
| `docs/DEPLOYMENT.md` | Production deployment, transition and rollback |
| `docs/DEMO.md` | Demo operation and scenarios |
| `docs/SEASONS.md` | Season and rankings rules |
| `SECURITY.md` | Vulnerability reporting |
