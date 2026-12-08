#!/usr/bin/env bash
# Check that the stack answers.
#
#   ops/check.sh local            on the server: through Caddy on port 80 (Host headers), no DNS or HTTPS needed
#   ops/check.sh public [site]    from anywhere: real names over HTTPS (site check only after the cut-over)
#
# Exit code is the number of failed checks.
set -uo pipefail

DOMAIN=${DOMAIN:-shibajichakraborty.science}
mode=${1:-local}
fail=0

check() { # label url [extra curl args...]  -> expects HTTP 200
  local label=$1 url=$2; shift 2
  local out code
  out=$(curl -sS -o /dev/null -w '%{http_code} %{time_total}s' --max-time 90 "$@" "$url" 2>&1) || true
  code=${out%% *}
  if [ "$code" = 200 ]; then printf '  ok    %-28s %s\n' "$label" "$out"
  else printf '  FAIL  %-28s %s  (%s)\n' "$label" "$out" "$url"; fail=$((fail + 1)); fi
}

case "$mode" in
  local)
    # Read the names Caddy serves from .env (defaults are the *.localhost names).
    here=$(cd "$(dirname "$0")/.." && pwd)
    env_get() { grep -E "^$1=" "$here/.env" 2>/dev/null | tail -1 | cut -d= -f2-; }
    host() { local v; v=$(env_get "$1"); v=${v:-$2}; v=${v#http://}; v=${v#https://}; echo "${v%%/*}"; }
    api=$(host API_ADDR api.localhost); stats=$(host STATS_ADDR stats.localhost); site=$(host SITE_ADDR localhost)
    # Real names redirect HTTP to HTTPS, so ask Caddy for HTTPS with the name resolved to this machine.
    req() { case "$1" in *localhost) echo "http://$1";; *) echo "https://$1";; esac; }
    res() { case "$1" in *localhost) ;; *) echo "--resolve $1:443:127.0.0.1";; esac; }
    echo "Through Caddy on this machine (api=$api stats=$stats site=$site):"
    # shellcheck disable=SC2046
    {
      check "api index"            "$(req "$api")/"                         $(res "$api")
      check "xrap health"          "$(req "$api")/xrap/health"              $(res "$api")
      check "xrap now"             "$(req "$api")/xrap/v1/now"              $(res "$api")
      check "scubas health"        "$(req "$api")/scubas/health"            $(res "$api")
      check "geopulse health"      "$(req "$api")/geopulse/health"          $(res "$api")
      check "umami heartbeat"      "$(req "$stats")/api/heartbeat"          $(res "$stats")
      check "website health"       "$(req "$site")/api/health.json"         $(res "$site")
      check "website /now"         "$(req "$site")/now.html"                $(res "$site")
    }
    ;;
  public)
    echo "Over the internet (HTTPS, $DOMAIN):"
    check "api index"            "https://api.$DOMAIN/"
    check "xrap health"          "https://api.$DOMAIN/xrap/health"
    check "xrap docs"            "https://api.$DOMAIN/xrap/docs"
    check "scubas health"        "https://api.$DOMAIN/scubas/health"
    check "geopulse health"      "https://api.$DOMAIN/geopulse/health"
    check "umami heartbeat"      "https://stats.$DOMAIN/api/heartbeat"
    if [ "${2:-}" = site ]; then
      check "website home"       "https://$DOMAIN/"
      check "website server mode" "https://$DOMAIN/api/health.json"
      check "website /now"       "https://$DOMAIN/now.html"
      check "old blog URL"       "https://$DOMAIN/blog/solar-burps.html"
      code=$(curl -s -o /dev/null -w '%{http_code} %{redirect_url}' "https://www.$DOMAIN/cv.html")
      if [ "$code" = "301 https://$DOMAIN/cv.html" ]; then echo "  ok    www redirect                 $code"
      else echo "  FAIL  www redirect                 $code"; fail=$((fail + 1)); fi
    fi
    for h in "api.$DOMAIN" "stats.$DOMAIN"; do
      end=$(echo | openssl s_client -servername "$h" -connect "$h:443" 2>/dev/null | openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2)
      if [ -n "$end" ]; then echo "  cert  $h valid until $end"; else echo "  FAIL  no certificate from $h"; fail=$((fail + 1)); fi
    done
    ;;
  *) echo "usage: $0 local | public [site]"; exit 2 ;;
esac

echo "$fail failed"
exit "$fail"
