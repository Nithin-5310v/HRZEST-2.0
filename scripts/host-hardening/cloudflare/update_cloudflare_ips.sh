#!/usr/bin/env bash
# Cloudflare edge (docs/CLOUDFLARE.md): keep the server's copy of Cloudflare's
# address ranges current. nginx trusts CF-Connecting-IP only from these ranges,
# and the host firewall lets 80/443 in only from them.
#
#   sudo bash scripts/host-hardening/cloudflare/update_cloudflare_ips.sh [options]
#
#   (no option)         fetch https://www.cloudflare.com/ips-v4 and ips-v6 and
#                       check them. If they changed: save them in
#                       /etc/hrzest/cloudflare, rewrite the nginx real-IP snippet
#                       (only when nginx is in Cloudflare mode) and reload nginx;
#                       the old snippet is put back if `nginx -t` fails.
#   --install-timer     also install a weekly systemd timer that runs this script
#   --print-realip DIR  print the nginx snippet for DIR/ips-v4.txt and
#                       DIR/ips-v6.txt, change nothing (install_nginx_waf.sh uses it)
#   --dry-run           fetch and check, print what would change, change nothing
#
# A new range must also be let through the host firewall and the AWS security
# group. The script does not change either (both carry settings it does not
# know): it says so and exits 3, which leaves the timer's unit "failed" so
# `systemctl --failed` shows it.
set -euo pipefail

STATE=/etc/hrzest/cloudflare
SNIPPET=/etc/nginx/snippets/hrzest-realip.conf
INSTALL_TIMER=0
PRINT_DIR=""
DRY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --install-timer) INSTALL_TIMER=1; shift ;;
    --print-realip) PRINT_DIR="${2:-}"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    -h|--help) sed -n '2,21p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
die() { echo "ERROR: $*" >&2; exit 1; }

ranges() {  # ranges FILE: the CIDRs in FILE, one per line, comments and blanks dropped
  tr -d '\r' < "$1" | sed -e 's/#.*//' -e 's/[[:space:]]//g' -e '/^$/d'
}

print_realip() {  # print_realip DIR
  local dir="$1" f c
  echo "# Written by update_cloudflare_ips.sh. Real client address behind Cloudflare:"
  echo "# CF-Connecting-IP is trusted only when the TCP peer is one of Cloudflare's ranges."
  for f in "$dir/ips-v4.txt" "$dir/ips-v6.txt"; do
    [ -s "$f" ] || die "missing $f"
    while read -r c; do
      [[ "$c" =~ ^[0-9a-fA-F:.]+/[0-9]{1,3}$ ]] || die "not a CIDR in $f: $c"
      echo "set_real_ip_from $c;"
    done < <(ranges "$f")
  done
  echo "real_ip_header CF-Connecting-IP;"
}

if [ -n "$PRINT_DIR" ]; then print_realip "$PRINT_DIR"; exit 0; fi
[ "$DRY" = 1 ] || [ "$(id -u)" = 0 ] || die "run as root (or with --dry-run)"

TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
for v in 4 6; do
  curl -fsS --max-time 30 --proto '=https' "https://www.cloudflare.com/ips-v$v" > "$TMP/raw-v$v" \
    || die "could not fetch https://www.cloudflare.com/ips-v$v; nothing changed"
  ranges "$TMP/raw-v$v" > "$TMP/ips-v$v.txt"
done

# The lists must look like Cloudflare's: enough ranges, the right family, all
# public. A captive portal or an error page must never become the trust list.
python3 - "$TMP" <<'EOF' || die "the fetched lists look wrong; nothing changed"
import ipaddress, pathlib, sys
d = pathlib.Path(sys.argv[1])
for name, family, least in (("ips-v4.txt", 4, 10), ("ips-v6.txt", 6, 3)):
    nets = [ipaddress.ip_network(line) for line in (d / name).read_text().split()]
    if len(nets) < least or len(nets) > 200:
        sys.exit(f"{name}: {len(nets)} ranges")
    for n in nets:
        if n.version != family or not n.is_global or n.prefixlen < 8:
            sys.exit(f"{name}: unexpected range {n}")
EOF

install_timer() {
  local self; self="$(readlink -f "$0")"
  if [ "$DRY" = 1 ]; then echo "[dry-run] install hrzest-cloudflare-ips.timer (weekly)"; return; fi
  cat > /etc/systemd/system/hrzest-cloudflare-ips.service <<EOF
[Unit]
Description=Refresh Cloudflare's address ranges for nginx (docs/CLOUDFLARE.md)
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
ExecStart=/bin/bash $self
EOF
  cat > /etc/systemd/system/hrzest-cloudflare-ips.timer <<'EOF'
[Unit]
Description=Weekly refresh of Cloudflare's address ranges

[Timer]
OnCalendar=weekly
RandomizedDelaySec=6h
Persistent=true

[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
  systemctl enable --now hrzest-cloudflare-ips.timer >/dev/null
  echo "timer: hrzest-cloudflare-ips.timer enabled (weekly)"
}
[ "$INSTALL_TIMER" = 1 ] && install_timer

changed=0
for v in 4 6; do
  if [ -s "$STATE/ips-v$v.txt" ]; then
    cmp -s <(sort "$TMP/ips-v$v.txt") <(ranges "$STATE/ips-v$v.txt" | sort) || changed=1
  else
    changed=1
  fi
done
if [ "$changed" = 0 ]; then echo "Cloudflare ranges unchanged."; exit 0; fi

if [ "$DRY" = 1 ]; then
  echo "[dry-run] Cloudflare's ranges differ from $STATE:"
  diff <(cat "$STATE"/ips-v*.txt 2>/dev/null | sed -e 's/#.*//' -e '/^\s*$/d' | sort) \
       <(cat "$TMP"/ips-v4.txt "$TMP"/ips-v6.txt | sort) || true
  exit 0
fi

install -d -m 0755 "$STATE"
for v in 4 6; do
  { echo "# Cloudflare IPv$v ranges, fetched $(date -u +%Y-%m-%d) by update_cloudflare_ips.sh"; cat "$TMP/ips-v$v.txt"; } \
    > "$TMP/save-v$v"
  install -m 0644 "$TMP/save-v$v" "$STATE/ips-v$v.txt"
done
echo "saved the new ranges in $STATE"

if grep -q "CF-Connecting-IP" "$SNIPPET" 2>/dev/null; then
  cp -a "$SNIPPET" "$TMP/old-snippet"
  print_realip "$STATE" > "$SNIPPET"
  if nginx -t >/dev/null 2>&1; then
    systemctl reload nginx
    echo "nginx: real-IP ranges updated"
  else
    cp -a "$TMP/old-snippet" "$SNIPPET"
    die "nginx -t failed with the new ranges; the old snippet was put back"
  fi
else
  echo "nginx is not in Cloudflare mode ($SNIPPET); left alone"
fi
echo "ACTION NEEDED: Cloudflare's ranges changed. Re-run harden_host_firewall.sh --mode cloudflare" \
     "(with your usual options) and aws_sg_cloudflare.sh --apply, so the new ranges can reach the server." >&2
exit 3
