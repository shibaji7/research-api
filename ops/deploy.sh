#!/usr/bin/env bash
# Update the code and (re)start the whole stack. Run on the server as `deploy`:
#
#   /srv/research-api/ops/deploy.sh
#
# Pulls research-api (main) and the website (master), builds the images on the server, starts
# everything and waits until every container reports healthy, then checks the sites from inside.
# Refuses to start with missing or development-only secrets in .env.
#
# Settings (environment): RA_DIR (/srv/research-api), WEBSITE_DIR (/srv/website),
#   SKIP_PULL=1 (use the code as it is; CI), WAIT (600 s)
set -euo pipefail
trap 'echo "$(basename "$0"): failed at line $LINENO: $BASH_COMMAND" >&2' ERR

RA_DIR=${RA_DIR:-/srv/research-api}
WEBSITE_DIR=${WEBSITE_DIR:-/srv/website}
WAIT=${WAIT:-600}
cd "$RA_DIR"

say() { printf '\n== %s\n' "$*"; }
die() { echo "ERROR: $*" >&2; exit 1; }

[ -f .env ] || die ".env missing: cp .env.example .env and fill it in (see ops/README.md)"
env_get() { { grep -E "^$1=" .env || true; } | tail -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//'; }

say "Checking .env"
for k in UMAMI_APP_SECRET UMAMI_DB_PASSWORD; do
  v=$(env_get "$k")
  [ -n "$v" ] || die "$k is empty (generate one: openssl rand -hex 32)"
  [ "${#v}" -ge 32 ] || die "$k is shorter than 32 characters"
  case "$v" in *dev-only*) die "$k still has the development value";; esac
done
api=$(env_get API_ADDR); stats=$(env_get STATS_ADDR); site=$(env_get SITE_ADDR)
echo "api:   ${api:-http://api.localhost (default)}"
echo "stats: ${stats:-http://stats.localhost (default)}"
echo "site:  ${site:-http://localhost (default: website not public yet, phase 1)}"
if [ -n "$api$stats$site" ] && [ -z "$(env_get ACME_EMAIL)" ]; then
  echo "note: ACME_EMAIL is empty; Let's Encrypt works without it but cannot warn you about certificate problems"
fi
if [ "$(env_get CONTACT_MODE)" = live ]; then
  for k in CONTACT_TO CONTACT_FROM TURNSTILE_SITEKEY TURNSTILE_SECRET; do [ -n "$(env_get "$k")" ] || die "CONTACT_MODE=live needs $k"; done
  [ -n "$(env_get RESEND_API_KEY)$(env_get POSTMARK_TOKEN)" ] || die "CONTACT_MODE=live needs RESEND_API_KEY or POSTMARK_TOKEN"
fi

if [ "${SKIP_PULL:-}" != 1 ]; then
  say "Updating code"
  git -C "$RA_DIR" pull -q --ff-only
  git -C "$WEBSITE_DIR" fetch -q origin master && git -C "$WEBSITE_DIR" checkout -q master && git -C "$WEBSITE_DIR" merge -q --ff-only origin/master
fi
echo "research-api $(git -C "$RA_DIR" log -1 --format='%h %s')"
echo "website      $(git -C "$WEBSITE_DIR" log -1 --format='%h %s')"

say "Building and starting (this takes a few minutes the first time)"
export WEBSITE_DIR GIT_SHA
GIT_SHA=$(git -C "$RA_DIR" rev-parse --short HEAD)
docker compose build --pull
docker compose up -d --remove-orphans --wait --wait-timeout "$WAIT" || {
  docker compose ps
  docker compose logs --tail 40
  die "some containers did not become healthy"
}
docker compose ps --format 'table {{.Service}}\t{{.Status}}'
docker image prune -f >/dev/null

say "Checking from inside the server"
"$RA_DIR/ops/check.sh" local
echo
echo "Deployed. From outside: ops/check.sh public   (on any machine with this repository)"
