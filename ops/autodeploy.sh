#!/usr/bin/env bash
# Redeploy when research-api (main) or the website (master) has new commits on GitHub, so a merged
# article or code change goes live without anyone logging in. Cron runs it every 5 minutes as `deploy`
# (/etc/cron.d/research-autodeploy, installed by bootstrap.sh); output goes to the system log:
#
#   journalctl -t autodeploy --since today
#
# Quiet when nothing changed. One attempt per new commit: if that deploy fails, it is not retried until
# the next commit (or a manual ops/deploy.sh). Pause it with `touch /srv/research-api/.autodeploy-off`.
# DRY_RUN=1 only reports what it would do.
set -euo pipefail
trap 'echo "$(basename "$0"): failed at line $LINENO: $BASH_COMMAND" >&2' ERR

RA_DIR=${RA_DIR:-/srv/research-api}
WEBSITE_DIR=${WEBSITE_DIR:-/srv/website}

[ -f "$RA_DIR/.autodeploy-off" ] && exit 0
# The same lock as deploy.sh: skip this round while any deploy is running.
exec 9>/tmp/research-deploy.lock
flock -n 9 || exit 0

changed=""
behind() { # dir branch -> true when origin has commits this checkout does not
  git -C "$1" fetch -q origin "$2"
  [ "$(git -C "$1" rev-parse HEAD)" != "$(git -C "$1" rev-parse "origin/$2")" ]
}
if behind "$RA_DIR" main; then changed="research-api"; fi
if behind "$WEBSITE_DIR" master; then changed="$changed website"; fi
[ -n "$changed" ] || exit 0

if [ "${DRY_RUN:-}" = 1 ]; then echo "would deploy (new commits in:$changed)"; exit 0; fi
echo "new commits in:$changed; deploying"
DEPLOY_LOCK_HELD=1 "$RA_DIR/ops/deploy.sh"
