# Initial setup

This guide starts a new Miootz installation with native passkeys. For an
existing installation using Pocket ID, follow the upgrade instructions in
the [deployment guide](docs/DEPLOYMENT.md#upgrade-from-pocket-id).

## Prerequisites

Install Docker and Docker Compose. Use a domain you control for production,
or hostnames resolving to your development machine for local use. Browser
passkeys require a secure origin and a certificate trusted by the device.

Copy the applicable environment example before starting Compose.

```bash
cp .env.dev.example .env.dev  # local development
cp .env.example .env          # production
```

Set `APP_DOMAIN`, `API_DOMAIN`, and `PUBLIC_APP_URL`. The latter must be
the exact browser origin, including the port if present, with no trailing
slash. The browser calls the API through `/api` on the app origin.
`AUTH_MODE=native` is the default in the examples. Set database and audit
database paths to the persistent `/data` mount. Configure the VAPID values
if you want Web Push. The VAPID contact address is a protocol contact, and
does not enable email delivery.

## Local development TLS

Add the development hostnames to local DNS or `/etc/hosts`.

```text
127.0.0.1 app.miootz.local api.miootz.local
```

Install [mkcert](https://github.com/FiloSottile/mkcert), then issue a
certificate trusted by the browser.

```bash
mkcert -install
mkdir -p docker/traefik/certs
mkcert -cert-file docker/traefik/certs/cert.pem \
  -key-file docker/traefik/certs/key.pem \
  app.miootz.local api.miootz.local
```

Trust the mkcert CA on every test device. Include the auth hostname in both
the certificate and DNS if you use the Pocket ID transition profile. Start
the dev stack and create the first administrator's link.

```bash
./scripts/bootstrap.sh --dev --admin-name 'Your Name'
```

The command prints a single-use link. Open it at the app's HTTPS origin to
register the administrator's passkey. Keep the link private. Afterward,
admins can add players and share their invitation links.

## Production HTTPS (Let's Encrypt)

Point the app and API DNS records at the server. Set `ACME_EMAIL` in
`.env` and allow inbound TCP ports 80 and 443. Only publish IPv6 records if
the server is reachable over IPv6. With Cloudflare, start with DNS-only
records. If enabling its proxy later, use Full (strict) TLS and allow ACME
HTTP-01 challenges.

Traefik obtains and renews certificates. Keep and protect the
`traefik_acme` volume. `docker compose down -v` deletes it.

Run:

```bash
./scripts/bootstrap.sh --admin-name 'Your Name'
```

Open the printed link in a trusted browser and create the passkey. Verify
the site loads over HTTPS and inspect Traefik logs if certificate issuance
fails. See the [deployment guide](docs/DEPLOYMENT.md) for release workflows,
server secrets, backups and recovery.

## Starting and recovering accounts

Some passkey providers omit the account identifier on the first sign-in
prompt. Miootz then asks once more for the same passkey. Approve both prompts
only if you started the sign-in. The second request uses a fresh challenge
restricted to that account and credential. No session starts until it succeeds.

An admin creates a player in **Admin → Players**, then shares the invitation
link privately. The player opens it and registers a passkey. Players can add
another passkey from their profile. Invitations last seven days. Only the
latest link for a player works. Sign-out removes the current browser's
notification subscription when the browser supplies its endpoint. Sessions
expire after 30 days of inactivity or 90 days in total.

To issue an administrator enrollment link after starting the stack, run the
command printed by `bootstrap.sh`. With the production Compose stack it is:

```bash
docker compose --env-file .env -f docker-compose.yml exec -T api \
  uv run python -m app.cli_auth bootstrap --name 'Your Name'
```

**Recovery removes all previous passkeys, sessions and push subscriptions
when the new passkey is saved.** Recovery links expire after 15 minutes.
If a player loses their passkeys, an admin can issue a recovery link from
Miootz. For an administrator locked out of the installation, a trusted
operator can issue one using that player's existing numeric user ID:

```bash
docker compose --env-file .env -f docker-compose.yml exec -T api \
  uv run python -m app.cli_auth recover --user-id 1
```

Use the actual user ID and send the link privately after verifying the
recipient. The command prints a time-limited, single-use link. Choose
`docker-compose.dev.yml` and `.env.dev` for the development stack.

## Upgrade from Pocket ID

To keep existing passkeys, follow the [offline import procedure](docs/DEPLOYMENT.md#import-existing-pocket-id-passkeys) and retain the original passkey hostname. If players will enroll new passkeys instead, use [transition mode](docs/DEPLOYMENT.md#upgrade-from-pocket-id). Keep the Pocket ID configuration and data until sign-in and recovery are verified.
