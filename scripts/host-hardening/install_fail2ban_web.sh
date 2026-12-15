#!/usr/bin/env bash
# fail2ban jails for the web tier (docs/FIREWALL.md, layer 3): ModSecurity
# refusals, sustained rate-limit refusals, failed API sign-ins. Run after
# install_nginx_waf.sh (it creates the logs these jails read).
#
#   sudo bash scripts/host-hardening/install_fail2ban_web.sh [--ignore CIDRS] [--dry-run]
#
#   --ignore CIDRS   comma-separated addresses never to ban (office egress IPs,
#                    uptime monitors); the same list as WAF_NEVER_BAN_CIDRS
#   --cloudflare     behind Cloudflare (docs/CLOUDFLARE.md): also send every
#                    ban to Cloudflare as an IP Access Rule, because a
#                    host-level ban cannot stop traffic that arrives from
#                    Cloudflare. Needs CF_API_TOKEN (Zone > Firewall Services >
#                    Edit) and CF_ZONE_ID in the environment; they go into a
#                    root-only file, never onto the command line.
#   --dry-run        print what would change, change nothing
#
# Each filter is checked against a sample log line before anything is
# installed, `fail2ban-client -t` must accept the result, and on failure the
# previous files are put back. The SSH and recidive jails
# (install_ssh_hardening.sh) are not touched.
#
# The jails never ban an address listed in /run/hrzest-fw/shared.txt (offices
# several signed-in accounts share, and addresses an analyst trusted). The
# firewall agent writes that file; update the agent too
# (install_firewall_agent.sh), or the list stays empty and nothing changes.
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)/fail2ban"
IGNORE=""
CLOUDFLARE=0
DRY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --ignore) IGNORE="$2"; shift 2 ;;
    --cloudflare) CLOUDFLARE=1; shift ;;
    --dry-run) DRY=1; shift ;;
    -h|--help) sed -n '2,21p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
die() { echo "ERROR: $*" >&2; exit 1; }
IGNORE_LIST=""
if [ -n "$IGNORE" ]; then
  IFS=',' read -r -a _c <<< "$IGNORE"
  for c in "${_c[@]}"; do
    c="$(echo "$c" | tr -d ' ')"
    [[ "$c" =~ ^[0-9a-fA-F:.]+(/[0-9]{1,3})?$ ]] || die "--ignore: not an address or CIDR: $c"
    IGNORE_LIST="$IGNORE_LIST $c"
  done
fi
[ "$DRY" = 1 ] || [ "$(id -u)" = 0 ] || die "run as root (or with --dry-run)"
if [ "$CLOUDFLARE" = 1 ]; then
  [[ "${CF_ZONE_ID:-}" =~ ^[0-9a-f]{32}$ ]] || die "--cloudflare needs CF_ZONE_ID (32 hex characters, the zone's Overview page)"
  [[ "${CF_API_TOKEN:-}" =~ ^[A-Za-z0-9_-]{30,}$ ]] || die "--cloudflare needs CF_API_TOKEN (an API token with Zone > Firewall Services > Edit)"
  [ "$DRY" = 1 ] || [ -f /etc/fail2ban/action.d/cloudflare-token.conf ] \
    || die "this fail2ban has no cloudflare-token action (fail2ban 1.0 or later has it)"
  command -v curl >/dev/null 2>&1 || die "--cloudflare needs curl (fail2ban's cloudflare-token action calls it)"
  # Ask Cloudflare before saving the token. The stock action runs `curl -s` and
  # ignores the answer, so a mistyped or doubly pasted token would sit in the
  # jail file and every ban would fail without a trace. The header goes in on
  # stdin, so the token never shows in the process list.
  if [ "$DRY" = 0 ]; then
    cf_reply="$(printf 'Authorization: Bearer %s\n' "$CF_API_TOKEN" \
      | curl -s -m 20 -H @- "https://api.cloudflare.com/client/v4/zones/$CF_ZONE_ID/firewall/access_rules/rules?per_page=1" || true)"
    grep -qE '"success": ?true' <<<"$cf_reply" \
      || die "Cloudflare refused CF_API_TOKEN for zone $CF_ZONE_ID: it needs Zone > Firewall Services > Edit on this zone, and its IP filter must allow this server (paste it once: ${#CF_API_TOKEN} characters now)"
  fi
fi

if ! command -v fail2ban-client >/dev/null 2>&1; then
  if [ "$DRY" = 1 ]; then echo "[dry-run] apt-get install -y fail2ban"
  else DEBIAN_FRONTEND=noninteractive apt-get install -y -qq fail2ban; fi
fi

# ── check each filter against a line of the format it reads ──────────────────
check() {  # check <filter> <sample line> <expected address>
  local filter="$1" line="$2" ip="$3" out
  if [ "$DRY" = 1 ] && ! command -v fail2ban-regex >/dev/null 2>&1; then return; fi
  out=$(fail2ban-regex "$line" "$SRC/filter-$filter.conf" 2>&1 || true)
  echo "$out" | grep -qE "Lines: 1 lines, 0 ignored, 1 matched" \
    || { echo "$out" >&2; die "filter $filter does not match its sample line"; }
  echo "filter $filter: matches ($ip)"
}
check hrzest-modsec \
  '2026/11/21 06:21:24 [error] 57#57: *3 [client 203.0.113.5] ModSecurity: Access denied with code 403 (phase 2). Matched "Operator `Ge'"'"' with parameter `5'"'"' against variable `TX:BLOCKING_INBOUND_ANOMALY_SCORE'"'"' (Value: `30'"'"' )' \
  203.0.113.5
check hrzest-nginx-limit \
  '2026/11/21 06:21:25 [error] 57#57: *140 limiting requests, excess: 60.120 by zone "hzwaf_login", client: 203.0.113.6, server: hrzest.com, request: "POST /acme/admin_login HTTP/2.0", host: "hrzest.com"' \
  203.0.113.6
check hrzest-nginx-auth \
  '{"time":"2026-11-21T06:21:24+00:00","remote_addr":"203.0.113.7","method":"POST","uri":"/acme/api/login","status":401,"bytes":40,"rt":0.012,"host":"hrzest.com","ua":"okhttp/4.12","referer":"","request_id":"abc","upstream_status":"401"}' \
  203.0.113.7

# ── install (with backups) ───────────────────────────────────────────────────
STAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP="/etc/fail2ban/hrzest-backups/$STAMP"
TOUCHED=()
put() {
  local src="$1" dest="$2"
  if [ "$DRY" = 1 ]; then echo "[dry-run] write $dest"; return; fi
  TOUCHED+=("$dest")
  if [ -e "$dest" ]; then mkdir -p "$BACKUP$(dirname "$dest")"; cp -a "$dest" "$BACKUP$dest"; fi
  install -D -m 0644 "$src" "$dest"
}
restore() {
  for f in "${TOUCHED[@]}"; do
    if [ -e "$BACKUP$f" ]; then cp -a "$BACKUP$f" "$f"; else rm -f "$f"; fi
  done
}
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
sed "s#__IGNOREIP__#${IGNORE_LIST# }#" "$SRC/jail-hrzest-web.local" > "$TMP/jail"
put "$SRC/filter-hrzest-modsec.conf"      /etc/fail2ban/filter.d/hrzest-modsec.conf
put "$SRC/filter-hrzest-nginx-limit.conf" /etc/fail2ban/filter.d/hrzest-nginx-limit.conf
put "$SRC/filter-hrzest-nginx-auth.conf"  /etc/fail2ban/filter.d/hrzest-nginx-auth.conf
put "$TMP/jail"                           /etc/fail2ban/jail.d/hrzest-web.local
# The jails' ignorecommand: addresses signed-in accounts share are never banned.
put "$SRC/hrzest-shared-ip"               /usr/local/sbin/hrzest-shared-ip
[ "$DRY" = 1 ] || chmod 0755 /usr/local/sbin/hrzest-shared-ip
CF_JAIL=/etc/fail2ban/jail.d/hrzest-web-cloudflare.local
if [ "$CLOUDFLARE" = 1 ]; then
  if [ "$DRY" = 1 ]; then echo "[dry-run] write $CF_JAIL (root-only: it holds the API token)"
  else
    TOUCHED+=("$CF_JAIL")
    if [ -e "$CF_JAIL" ]; then mkdir -p "$BACKUP$(dirname "$CF_JAIL")"; cp -a "$CF_JAIL" "$BACKUP$CF_JAIL"; fi
    (
      umask 077
      echo "# Written by install_fail2ban_web.sh --cloudflare. Root-only: it holds an API token."
      echo "# Behind Cloudflare a host-level ban cannot stop web traffic, so each ban"
      echo "# also becomes a Cloudflare IP Access Rule (removed again at unban)."
      echo "# notes: the action's default label \"Fail2Ban <name>\" has a space, and its"
      echo "# unban puts the label unencoded into a URL that curl refuses, so the rule"
      echo "# would never be removed. A label without spaces keeps unban working."
      for j in hrzest-modsec hrzest-nginx-limit hrzest-nginx-auth; do
        printf '\n[%s]\naction = %%(action_)s\n         cloudflare-token[cfzone="%s", cftoken="%s", notes="fail2ban-%s"]\n' \
          "$j" "$CF_ZONE_ID" "$CF_API_TOKEN" "$j"
      done
    ) > "$TMP/cf"
    install -D -m 0600 "$TMP/cf" "$CF_JAIL"
  fi
fi
[ "$DRY" = 1 ] && { echo "dry run: nothing changed."; exit 0; }

# The jails read these files; fail2ban refuses to start a jail whose log is missing.
for f in /var/log/nginx/hrzest-error.log /var/log/nginx/hrzest-access.json; do
  [ -e "$f" ] || { install -m 0640 -o www-data -g adm /dev/null "$f"; }
done

if ! fail2ban-client -t >"$TMP/t.log" 2>&1; then
  cat "$TMP/t.log" >&2
  restore
  die "fail2ban rejected the configuration; the previous files were put back"
fi
# Restart, not reload: a reload kept the running jails' old action list, so a
# newly added cloudflare-token action never ran (seen 2026-12-03). Current bans
# come back from fail2ban's database when it starts.
if [ -d /run/systemd/system ]; then
  systemctl enable --quiet fail2ban
  systemctl restart fail2ban
else
  fail2ban-client reload --restart >/dev/null 2>&1 || fail2ban-client start >/dev/null
fi
for _ in $(seq 15); do fail2ban-client ping >/dev/null 2>&1 && break; sleep 1; done
sleep 2
for j in hrzest-modsec hrzest-nginx-limit hrzest-nginx-auth; do
  fail2ban-client status "$j" >/dev/null 2>&1 && echo "jail $j: running" || echo "WARNING: jail $j is not running (fail2ban-client status $j)" >&2
  if [ -f "$CF_JAIL" ]; then
    fail2ban-client get "$j" actions 2>/dev/null | grep -q cloudflare-token \
      && echo "jail $j: bans also go to Cloudflare" \
      || echo "WARNING: jail $j does not run the cloudflare-token action" >&2
  fi
done
echo "done."
