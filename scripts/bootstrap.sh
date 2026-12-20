#!/usr/bin/env bash
# Start Miootz and optionally issue the first administrator's enrollment link.
# Usage: ./scripts/bootstrap.sh [--dev] [--admin-name NAME]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

DEV=false
ADMIN_NAME=""
COMPOSE_FILE="docker-compose.yml"
ENV_FILE=".env"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dev)
      DEV=true
      COMPOSE_FILE="docker-compose.dev.yml"
      ENV_FILE=".env.dev"
      shift
      ;;
    --admin-name)
      [[ $# -ge 2 && -n "$2" ]] || { echo "Provide a name after --admin-name." >&2; exit 1; }
      ADMIN_NAME="$2"
      shift 2
      ;;
    -h|--help)
      echo "Usage: $0 [--dev] [--admin-name NAME]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

if [[ ! -f "$ENV_FILE" ]]; then
  cp "$ENV_FILE.example" "$ENV_FILE"
  echo "Created $ENV_FILE from its example. Configure the domains and public URL before continuing."
  exit 1
fi

# Read simple KEY=value entries without printing credentials or evaluating shell code.
env_get() {
  awk -v key="$1" '
    $0 ~ "^[[:space:]]*" key "=" {
      value = substr($0, index($0, "=") + 1)
      sub(/[[:space:]]+#.*/, "", value)
      gsub(/^[[:space:]\047\042]+|[[:space:]\047\042]+$/, "", value)
    }
    END { print value }
  ' "$ENV_FILE"
}

for key in APP_DOMAIN API_DOMAIN PUBLIC_APP_URL; do
  [[ -n "$(env_get "$key")" ]] || { echo "Set $key in $ENV_FILE." >&2; exit 1; }
done
auth_mode="$(env_get AUTH_MODE)"
case "$auth_mode" in
  native) ;;
  transition)
    if [[ -n "$(env_get WEBAUTHN_RP_ID)" || -n "${WEBAUTHN_RP_ID:-}" ]]; then
      echo "Unset WEBAUTHN_RP_ID while AUTH_MODE=transition; Pocket ID must retain its host until it is stopped." >&2
      exit 1
    fi
    for key in AUTH_DOMAIN ENCRYPTION_KEY; do
      [[ -n "$(env_get "$key")" ]] || { echo "Set $key in $ENV_FILE for transition mode." >&2; exit 1; }
    done
    ;;
  *)
    echo "Set AUTH_MODE=native for new installations or offline passkey imports or AUTH_MODE=transition for new enrollment via Pocket ID in $ENV_FILE." >&2
    exit 1
    ;;
esac
export AUTH_MODE="$auth_mode"

compose=(docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE")
if [[ "$auth_mode" == "transition" ]]; then
  compose+=(--profile transition)
fi
"${compose[@]}" up -d --build

if [[ -n "$ADMIN_NAME" ]]; then
  ready=false
  for _ in {1..30}; do
    if "${compose[@]}" exec -T api python -c 'import os, urllib.request; urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8000/health", headers={"Host": os.environ["APP_DOMAIN"]}), timeout=2)' </dev/null >/dev/null 2>&1; then
      ready=true
      break
    fi
    sleep 2
  done
  "$ready" || { echo 'API did not become ready. Check the API logs.' >&2; exit 1; }
  "${compose[@]}" exec -T api uv run python -m app.cli_auth bootstrap --name "$ADMIN_NAME"
fi

port_suffix=""
$DEV && port_suffix=":8443"
echo "Miootz: https://$(env_get APP_DOMAIN)${port_suffix}"
if [[ -z "$ADMIN_NAME" ]]; then
  echo 'Create the first administrator link:'
  printf '  %q ' "${compose[@]}" exec -T api uv run python -m app.cli_auth bootstrap --name 'Your Name'
  echo
fi
