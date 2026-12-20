# Deploy with GitHub Actions

The deployment workflows send the selected Git commit to a Linux server over SSH, build it with Docker Compose, and check the running services. Production and the public demo use different Compose projects and separate data. Existing server environment files and databases are not transferred back to GitHub.

Publishing a stable release tag such as `v1.2.3` deploys the demo. Use **Actions → Deploy demo → Run workflow** or **Actions → Deploy production → Run workflow** to deploy a stable tag manually. Production is never deployed automatically. Select the protected default branch as the workflow branch and enter the tag to deploy. Protect release tags against unauthorized changes and configure required reviewers for the production environment.

## Before using an existing production installation

Back up the existing databases, Pocket ID data, encryption key, `.env`, and Traefik's ACME volume before changing how the stack runs. Stop the API before copying SQLite databases. **Do not switch database paths or recreate the old API container until you have located and copied its actual databases.** Older settings may store them inside the container at `/app/data` instead of the persistent `/data` mount. Follow the database recovery and migration steps in the [README](../README.md) first.

This workflow uses Compose project `miootz`, production data at `~/miootz/production/data`, and ACME volume `miootz_traefik_acme`. If your existing project or volume has a different name, plan and verify its migration before enabling deployment. Never use `docker compose down -v` on a production stack.

## Server and GitHub setup

Install Docker Engine, the Compose plugin, Git, `flock` (from util-linux), and an SSH server. The deploy account must be able to use Docker without an interactive password. Docker access is effectively root-level access, so use a dedicated account and key and protect the account accordingly. The server must be able to build the images and reach the container registries and package registries. The two environments may use different servers or the same server and account.

Create GitHub Actions environments named `demo` and `production`. Add these **environment secrets**, using the appropriate values for each server:

| Secret | Value |
| --- | --- |
| `SSH_HOST` | Server DNS name or IP address, without a username or port |
| `SSH_USER` | Deploy account on that server |
| `SSH_PRIVATE_KEY` | Dedicated private key accepted by the server |
| `SSH_KNOWN_HOSTS` | Complete `known_hosts` entry for the server's SSH host key |
| `DEPLOY_ENV` | Optional multiline environment file used only for first-time provisioning |
| `VAPID_PRIVATE_KEY_PEM` | Optional production-only private PEM used for Web Push recovery |

If `DEPLOY_ENV` is set and the target's host `.env` does not exist, the workflow creates it with mode `0600`. It never prints the secret or overwrites an existing `.env`. If the secret is absent, the host file must already exist. After provisioning, edit the host file securely and back it up; changing the GitHub secret does not update an existing installation. Preserve the database paths and other persistent settings across updates. During a Pocket ID transition also preserve its encryption key and API key. Do not delete the host file merely to apply a new secret.

After an authorized change to the active production host's `.env`, you can update
the recovery copy in GitHub without printing its contents. Run this from a trusted
computer with GitHub CLI access, replacing the SSH address and repository name:

```sh
(
  set -eu
  umask 077
  tmp=$(mktemp)
  trap 'rm -f "$tmp"' EXIT
  ssh deployer@server.example.com 'cat "$HOME/miootz/production/.env"' > "$tmp"
  test -s "$tmp"
  gh secret set DEPLOY_ENV --env production --repo OWNER/REPOSITORY < "$tmp"
)
```

This updates the secret for a future host; it does not change the active host.

For a new production installation, `DEPLOY_ENV` can contain the following, with all example values replaced:

```dotenv
APP_DOMAIN=app.example.com
API_DOMAIN=api.example.com
ACME_EMAIL=contact@example.com
AUTH_MODE=native
DATABASE_URL=sqlite+aiosqlite:////data/miootz.db
AUDIT_DATABASE_URL=sqlite+aiosqlite:////data/audit.db
PUBLIC_APP_URL=https://app.example.com
TRUSTED_HOSTS=app.example.com,api.example.com
```

See [.env.example](../.env.example) for optional settings. Set values as ordinary `KEY=value` lines compatible with both Docker Compose and the bootstrap script; do not use shell commands or untrusted input. Include any required Web Push settings and other custom values. Put demo values in the `demo` environment's separate `DEPLOY_ENV`, not in the production secret.

The workflow connects on SSH port 22 and requires a matching pinned host key. Obtain the host key fingerprint through a trusted channel, compare it with the output of `ssh-keygen -lf` for the entry, and only then save the complete entry as `SSH_KNOWN_HOSTS`. Do not trust a key merely because `ssh-keyscan` returned it. When a host key changes, verify the replacement and update the secret.

Restrict the environments to trusted workflow branches and release tags in GitHub. Require reviewers for `production`. For a manual run, GitHub evaluates the selected workflow branch against the environment's deployment rules; the tag entered in the form chooses the source to deploy. Only people who may run workflows and change trusted tags should have these permissions.

## First production setup

Point the app and API DNS names to the server. Open TCP ports 80 and 443 so Traefik can serve HTTPS and complete Let's Encrypt HTTP-01 challenges. Clone this repository as the deploy account into `~/miootz/production`, using the version you intend to run. Then prepare the persistent files:

```sh
cd ~/miootz/production
mkdir -p data
cp .env.example .env
chmod 600 .env
```

Edit `.env` and set `APP_DOMAIN`, `API_DOMAIN`, `ACME_EMAIL`,
`PUBLIC_APP_URL`, and `TRUSTED_HOSTS` to match your DNS. Keep
`AUTH_MODE=native` for a new installation. Use
`DATABASE_URL=sqlite+aiosqlite:////data/miootz.db` and
`AUDIT_DATABASE_URL=sqlite+aiosqlite:////data/audit.db` so the databases
are persistent.

Run bootstrap and create an administrator enrollment link:

```sh
export COMPOSE_PROJECT_NAME=miootz
export MIOOTZ_DATA_DIR="$HOME/miootz/production/data"
./scripts/bootstrap.sh --admin-name 'Your Name'
```

Open the printed, single-use link over HTTPS to create a passkey. The
production container's `/data` mount uses the persistent directory above. The
cloned checkout is only for first-time setup. Deployments use separate release
directories, with persistent `.env` and `data/`.

Alternatively, provide the production `DEPLOY_ENV` secret before the first
manual deployment and create `~/miootz/production/data`. The workflow
creates `.env` if absent. After deployment, run the administrator bootstrap
command from `~/miootz/production/current`. See [initial setup](../INITIAL_SETUP.md).

## Upgrade from Pocket ID

Back up both applications before starting. Stop Pocket ID before copying its
complete data directory, including its SQLite database, encryption key,
and uploads. Back up Miootz's application and audit databases, `.env`, and
the ACME volume. Confirm the backups can be restored. Keep the
existing Pocket ID hostname, OIDC client, group configuration, API key and
`ENCRYPTION_KEY` throughout enrollment. The v2 transition profile runs the
existing Pocket ID v2.19.3 image.

Set `AUTH_MODE=transition` explicitly in the existing production host
`.env`. Keep `AUTH_DOMAIN`, the Pocket ID settings and its existing
persistent data path. Set `PUBLIC_APP_URL` to the exact HTTPS app origin.
The deploy workflow requires an explicit `AUTH_MODE` and starts the
`transition` profile when selected. For source-based deployments use:

```sh
docker compose --project-name miootz --env-file .env -f docker-compose.yml --profile transition up -d --build
```

After deploying, check an existing admin and member can authenticate through
Pocket ID, register a Miootz passkey on their existing player records, then
sign in with those passkeys. Local admin flags persist. On enrollment, the
API also grants admin access if the live Pocket ID directory confirms membership
in the admins group. After enrollment, only local roles apply. Reissue unused
v1 welcome links in Miootz. Players who already redeemed a Pocket ID link
can use the transition sign-in to link their player record. Check the
notification-driven signup hold flow. Ask other players to enroll while the
transition is enabled. Existing Pocket ID avatars must be uploaded again in
Miootz. Check enrollment and pending user IDs with:

```sh
docker compose --project-name miootz --env-file .env -f docker-compose.yml --profile transition exec -T api \
  uv run python -m app.cli_auth status
```

Verify each player's enrollment and admin access before switching
`AUTH_MODE=native`. Keep backups until the transition is complete.
Once every account has a native passkey or an agreed recovery path, deploy
native mode and stop the old Pocket ID service explicitly:

```sh
docker compose --project-name miootz --env-file .env -f docker-compose.yml --profile transition stop pocket-id
```

Preserve Pocket ID data and keys for the agreed retention period before
removing them. In native mode, emergency recovery uses the local CLI described
in [initial setup](../INITIAL_SETUP.md#starting-and-recovering-accounts).

### Rollback

Take a fresh backup before rollback. To return to the previous v1 release,
stop the v2 services, restore the matching pre-upgrade Miootz and Pocket ID
data and environment, and deploy the previous release. Changes made after
the backup, including new passkeys and meetup activity, would need separate
reconciliation. Check database compatibility and rehearse this process before
the migration. Returning to transition mode in v2 keeps the native database
and requires the retained Pocket ID service and configuration.

### Enable Web Push

Generate a VAPID key pair using the commands in [.env.example](../.env.example).
Keep the private PEM in the persistent data directory with mode `0600`. In the
production host's `.env`, set `VAPID_PUBLIC_KEY` to the corresponding application
server key, `VAPID_PRIVATE_KEY` to the PEM's path inside `/data`, and
`VAPID_SUBJECT` to a contact email URI (such as `mailto:owner@example.com`)
or an HTTPS origin without a trailing slash.

For recovery or a new host, you can also store the private PEM as the optional
`VAPID_PRIVATE_KEY_PEM` secret in the **production** GitHub environment. The
workflow sends it over SSH without printing it and creates
`~/miootz/production/data/vapid-private.pem` with mode `0600` only when the file
does not exist. Create the data directory first; an existing key is never
overwritten. Set `VAPID_PRIVATE_KEY=/data/vapid-private.pem` in the host's `.env`
and make sure `VAPID_PUBLIC_KEY` matches this private key. Updating the GitHub
secret does not replace a key already on the host.

From the current release as the deploy account, apply the new settings with
`docker compose --project-name miootz --env-file .env up -d --no-deps --force-recreate api`.
Sign in over HTTPS and register a device in your profile. If the browser
already created a subscription but the server has no record of it, use
**Finish registering this device** in your profile.

Use **Admin → Tools → Send a test push notification to myself** to check
notifications on devices registered to your own account. The result reports
how many devices the push provider accepted, rejected, or marked expired.
Check the device itself to confirm delivery.
Preserve and back up the VAPID key pair across releases so registered devices
can continue receiving notifications.

## First demo setup

The public demo runs **Squad setup** and **Matchday** concurrently. Each room
has a separate API process and temporary SQLite database. The rooms reset
independently after an hour without activity or when their API restarts.
The demo uses sample accounts. Production data is separate from the demo. Only Traefik and the demo frontend share the demo ingress
network.

Create `~/miootz/demo/.env` on the demo server, or set the demo environment's `DEPLOY_ENV` secret before its first deployment, with values for your domain:

```dotenv
APP_DOMAIN=app.example.com
DEMO_SUBDOMAIN=demo
```

The demo address is `https://${DEMO_SUBDOMAIN}.${APP_DOMAIN}`. The default
subdomain is `demo`, so this example uses `https://demo.app.example.com`.
Create the corresponding DNS record. The room picker is at `/api/demo`, and
the rooms use `/squad/` and `/matchday/` on that host. See the
[demo guide](DEMO.md) for the scenarios and account options.

The demo expects Traefik with the Docker provider, a `websecure` entrypoint, a Let's Encrypt resolver named `letsencrypt`, and a Docker network named `miootz_demo_web`. The production Compose stack creates that network and attaches its Traefik service to it, so a demo on the same host needs no second proxy or port bindings. If you use a different network name, set the same `DEMO_INGRESS_NETWORK` in both environments.

On a separate demo-only host, provide an equivalent Traefik ingress. One option is to clone the repository into `~/miootz/ingress`, configure its `.env` with `ACME_EMAIL` and valid domain placeholders, and start **only** Traefik:

```sh
cd ~/miootz/ingress
docker compose --project-name miootz --env-file .env -f docker-compose.yml up -d traefik
```

This creates the ingress network and ACME volume without starting production services. The demo host also needs public ports 80 and 443 and DNS pointing to it for certificate issuance. An independently managed Traefik installation can be used instead if it meets the same entrypoint, resolver, and network requirements.

## Deploy and check

Publish a stable release to deploy the demo, or run the appropriate workflow manually and select a stable tag. GitHub uses separate concurrency groups for demo and production: a running deployment is not canceled, while a newer pending run can replace an older pending run. A host-side lock also rejects overlapping deployments to the same target. Each job has a 60-minute limit. The selected commit is archived from Git, so local untracked files, `.env`, and databases are not included.

Each target stores source under `~/miootz/<target>/releases/`. The `current`
link points to the last release that passed the internal health checks. The
checks cover the API and frontend, both rooms in demo, and Pocket ID when
production is in transition mode. After deployment, open the HTTPS site and verify the account
flow. For the demo, choose a scenario and sign in to both rooms. Inspect
Traefik logs if TLS fails.

A failed health check can leave the new containers running while `current` still points to the last healthy release. Inspect the containers and logs before retrying. To roll back, run the workflow with an earlier stable tag after checking that it supports the current database schema; application migrations and user data are not automatically reversed. Old release directories are kept for inspection and can consume disk space; remove only releases that are no longer needed after verifying they are not in use.
