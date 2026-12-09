#!/usr/bin/env bash
# Update the code and (re)start the whole stack. Run on the server as `deploy`:
#
#   /srv/research-api/ops/deploy.sh
#
# Pulls research-api (main) and the website (master), builds the images on the server, starts
# everything and waits until every container reports healthy, then checks the sites from inside.
# Refuses to start with a malformed analytics token or an incomplete live contact-form setup in .env.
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

# One deploy at a time (ops/autodeploy.sh takes the same lock and passes DEPLOY_LOCK_HELD=1).
if [ "${DEPLOY_LOCK_HELD:-}" != 1 ]; then
  exec 9>/tmp/research-deploy.lock
  flock -w 1800 9 || { echo "ERROR: another deploy has been running for 30 minutes" >&2; exit 1; }
fi
die() { echo "ERROR: $*" >&2; exit 1; }

[ -f .env ] || die ".env missing: cp .env.example .env and fill it in (see ops/README.md)"
env_get() { { grep -E "^$1=" .env || true; } | tail -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//'; }

say "Checking .env"
api=$(env_get API_ADDR); site=$(env_get SITE_ADDR)
echo "api:   ${api:-http://api.localhost (default)}"
echo "site:  ${site:-http://localhost (default: website not public yet, phase 1)}"
tok=$(env_get CF_BEACON_TOKEN)
if [ -n "$tok" ]; then
  [[ "$tok" =~ ^[0-9A-Za-z]{16,64}$ ]] || die "CF_BEACON_TOKEN should be just the token from the Cloudflare snippet (letters and digits)"
  echo "analytics: Cloudflare Web Analytics"
else
  echo "analytics: off (CF_BEACON_TOKEN empty)"
fi
if [ "$(env_get CONTACT_MODE)" = live ]; then
  for k in CONTACT_TO CONTACT_FROM TURNSTILE_SITEKEY TURNSTILE_SECRET; do [ -n "$(env_get "$k")" ] || die "CONTACT_MODE=live needs $k"; done
  [ -n "$(env_get RESEND_API_KEY)$(env_get POSTMARK_TOKEN)" ] || die "CONTACT_MODE=live needs RESEND_API_KEY or POSTMARK_TOKEN"
fi

if [ "${SKIP_PULL:-}" != 1 ]; then
  say "Updating code"
  git -C "$RA_DIR" pull -q --ff-only
  git -C "$WEBSITE_DIR" fetch -q origin master && git -C "$WEBSITE_DIR" checkout -q master && git -C "$WEBSITE_DIR" merge -q --ff-only origin/master
  # bash keeps reading the copy of this script it opened, so a pull that changed it would leave
  # the old steps running: start again with the new one (the lock stays held through exec).
  SKIP_PULL=1 DEPLOY_LOCK_HELD=1 exec "$RA_DIR/ops/deploy.sh"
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
# Caddyfile is mounted as a single file: after a pull that changed it, Caddy still sees the old
# copy until it restarts (and compose does not recreate it for that), so restart it then.
if [ "$(docker compose exec -T caddy cat /etc/caddy/Caddyfile | sha256sum)" != "$(sha256sum < Caddyfile)" ]; then
  echo "Caddyfile changed: restarting caddy"
  docker compose restart caddy
fi
docker compose ps --format 'table {{.Service}}\t{{.Status}}'
docker image prune -f >/dev/null
docker builder prune -f --filter until=168h >/dev/null   # build cache older than a week

say "Checking from inside the server"
"$RA_DIR/ops/check.sh" local

# The flare map needs a day of NOAA archive data per date (a download of several seconds on this
# server). Open the page's example links once, so their days sit in the cache before anyone clicks.
say "Warming the flare-map examples"
# shellcheck disable=SC2016  # the \${...} below are JavaScript template strings
timeout 300 docker compose exec -T website node -e '
const base = "http://127.0.0.1:4321", page = "/explore/flare-map.html";
(async () => {
  const html = await (await fetch(base + page)).text();
  const links = [...new Set([...html.matchAll(/href="(\/explore\/flare-map\.html\?time=[^"]+)"/g)].map(m => m[1].replaceAll("&amp;", "&")))];
  for (const l of links) {
    const t0 = Date.now(), r = await fetch(base + l).catch(e => ({ status: e.name }));
    console.log(`${r.status}  ${((Date.now() - t0) / 1000).toFixed(1)} s  ${l}`);
  }
})();' || echo "(warm-up did not finish; not fatal, the first visitor will wait instead)"
echo
echo "Deployed. From outside: ops/check.sh public   (on any machine with this repository)"
