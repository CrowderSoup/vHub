#!/usr/bin/env bash
# Set vHub's Forgejo repository secrets from your environment, without
# printing any of them. Run from anywhere:
#
#   POCKET_ID_CLIENT_ID=… POCKET_ID_CLIENT_SECRET=… VTODO_API_TOKEN=… scripts/set-secrets.sh
#
# Read from the environment (empty ones are skipped, so a re-run can set just one):
#   KAMAL_REGISTRY_PASSWORD, POCKET_ID_CLIENT_ID, POCKET_ID_CLIENT_SECRET, VTODO_API_TOKEN,
#   VJOURNAL_API_TOKEN, EMAIL_HOST_PASSWORD (a Resend API key, for invite emails),
#   SECRET_KEY, VUPLOAD_APP_KEY, SENTRY_DSN, PYROSCOPE_PASSWORD
# Filled in for you when unset:
#   KAMAL_REGISTRY_PASSWORD from FORGEJO_KAMAL_REGISTRY_PASSWORD if that's set: the
#                          registry is Forgejo's, and plain KAMAL_REGISTRY_PASSWORD
#                          may be another registry's
#   CROWDER_CLOUD_SSH_KEY  from ~/.ssh/crowder-cloud
#   DATABASE_URL           the vhub pool's URI, from crowder-cloud's Terraform output
#                          (CROWDER_CLOUD_DIR, default ~/Projects/github.com/CrowderSoup/crowder-cloud)
set -euo pipefail

REPO=CrowderSoup/vHub
API=https://git.crowdersoup.com/api/v1/repos/$REPO/actions/secrets
TOKEN=$(cat "${FORGEJO_TOKEN_FILE:-$HOME/.config/forgejo/token}")

if [ -n "${FORGEJO_KAMAL_REGISTRY_PASSWORD:-}" ]; then
  KAMAL_REGISTRY_PASSWORD=$FORGEJO_KAMAL_REGISTRY_PASSWORD
fi
if [ -z "${CROWDER_CLOUD_SSH_KEY:-}" ] && [ -r "$HOME/.ssh/crowder-cloud" ]; then
  CROWDER_CLOUD_SSH_KEY=$(cat "$HOME/.ssh/crowder-cloud")
fi
if [ -z "${DATABASE_URL:-}" ]; then
  dir=${CROWDER_CLOUD_DIR:-$HOME/Projects/github.com/CrowderSoup/crowder-cloud}
  DATABASE_URL=$(terraform -chdir="$dir/terraform" output -json database_pool_uris 2>/dev/null | jq -r '.vhub // empty' || true)
fi

set_secret() {
  local name=$1 value=$2
  if [ -z "$value" ]; then
    echo "skip  $name (empty)"
    return
  fi
  local status
  status=$(jq -n --arg v "$value" '{data: $v}' | curl -s -o /dev/null -w '%{http_code}' -X PUT \
    -H "Authorization: token $TOKEN" -H 'Content-Type: application/json' --data-binary @- "$API/$name")
  case $status in
    201|204) echo "set   $name" ;;
    *) echo "FAIL  $name (HTTP $status)"; return 1 ;;
  esac
}

for name in KAMAL_REGISTRY_PASSWORD CROWDER_CLOUD_SSH_KEY DATABASE_URL \
            POCKET_ID_CLIENT_ID POCKET_ID_CLIENT_SECRET VTODO_API_TOKEN VJOURNAL_API_TOKEN \
            EMAIL_HOST_PASSWORD SECRET_KEY VUPLOAD_APP_KEY SENTRY_DSN PYROSCOPE_PASSWORD; do
  set_secret "$name" "${!name:-}"
done
