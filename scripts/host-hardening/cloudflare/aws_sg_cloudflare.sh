#!/usr/bin/env bash
# Cloudflare edge (docs/CLOUDFLARE.md): let HTTP and HTTPS into the server's
# EC2 security group only from Cloudflare, so nobody can skip Cloudflare by
# connecting to the server's IP address. Run it wherever the AWS CLI is signed in.
#
#   bash scripts/host-hardening/cloudflare/aws_sg_cloudflare.sh --group-id sg-... [options]
#
#   --dry-run          print what --apply (or --revert) would change, change
#                      nothing; the default when neither is given
#   --apply            add Cloudflare's ranges on 80 and 443, then remove
#                      0.0.0.0/0 and ::/0 from those ports. Refused while
#                      --domain is not answered by Cloudflare yet (a cf-ray
#                      header), because the site would go dark.
#   --revert           the way back: open 80 and 443 to every IPv4 address again, then
#                      remove the Cloudflare rules
#   --domain D         the site to check before --apply (default hrzest.com)
#   --region R, --profile P   passed to the AWS CLI
#   --lists DIR        where ips-v4.txt and ips-v6.txt are (default: next to this script)
#
# Other rules (SSH from the admin's address) are never touched. Rules this
# script adds carry the description "cloudflare".
set -euo pipefail

GROUP=""
ACTION=apply
DRY=""
DOMAIN=hrzest.com
LISTS="$(cd "$(dirname "$0")" && pwd)"
AWSOPT=()

while [ $# -gt 0 ]; do
  case "$1" in
    --group-id) GROUP="$2"; shift 2 ;;
    --apply) ACTION=apply; DRY="${DRY:-0}"; shift ;;
    --revert) ACTION=revert; DRY="${DRY:-0}"; shift ;;
    --dry-run) DRY=1; shift ;;
    --domain) DOMAIN="$2"; shift 2 ;;
    --region) AWSOPT+=(--region "$2"); shift 2 ;;
    --profile) AWSOPT+=(--profile "$2"); shift 2 ;;
    --lists) LISTS="$2"; shift 2 ;;
    -h|--help) sed -n '2,21p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
die() { echo "ERROR: $*" >&2; exit 1; }
DRY="${DRY:-1}"   # without --apply or --revert: a preview of --apply
[[ "$GROUP" =~ ^sg-[0-9a-f]{8,17}$ ]] || die "--group-id must look like sg-0123456789abcdef0"

ranges() { tr -d '\r' < "$1" | sed -e 's/#.*//' -e 's/[[:space:]]//g' -e '/^$/d'; }
mapfile -t V4 < <(ranges "$LISTS/ips-v4.txt")
mapfile -t V6 < <(ranges "$LISTS/ips-v6.txt")
[ "${#V4[@]}" -ge 10 ] && [ "${#V6[@]}" -ge 3 ] || die "the lists in $LISTS look too short"
for c in "${V4[@]}" "${V6[@]}"; do [[ "$c" =~ ^[0-9a-fA-F:.]+/[0-9]{1,3}$ ]] || die "not a CIDR: $c"; done

aws_() { aws "${AWSOPT[@]}" "$@" | tr -d '\r'; }
current() {  # current PORT v4|v6: the sources allowed on PORT now, one per line
  local q
  if [ "$2" = v4 ]; then q="IpRanges[].CidrIp"; else q="Ipv6Ranges[].CidrIpv6"; fi
  aws_ ec2 describe-security-groups --group-ids "$GROUP" --output text \
    --query "SecurityGroups[0].IpPermissions[?IpProtocol=='tcp' && FromPort==\`$1\` && ToPort==\`$1\`].$q" | tr '\t' '\n' | sed -e '/^$/d' -e '/^None$/d'
}
change() {  # change authorize|revoke PORT v4|v6 CIDR...
  local verb="$1" port="$2" fam="$3" items="" c; shift 3
  [ $# -gt 0 ] || return 0
  for c in "$@"; do
    if [ "$fam" = v4 ]; then items+="{CidrIp=$c,Description=cloudflare},"; else items+="{CidrIpv6=$c,Description=cloudflare},"; fi
  done
  [ "$verb" = revoke ] && items="${items//,Description=cloudflare/}"
  local key=IpRanges; [ "$fam" = v6 ] && key=Ipv6Ranges
  echo "$verb tcp/$port $fam: $*"
  [ "$DRY" = 1 ] && return 0
  aws_ ec2 "$verb-security-group-ingress" --group-id "$GROUP" --output text \
    --ip-permissions "IpProtocol=tcp,FromPort=$port,ToPort=$port,$key=[${items%,}]" >/dev/null
}
missing() {  # missing "<current>" CIDR...: the CIDRs not in current
  local have="$1" c; shift
  for c in "$@"; do grep -qxF "$c" <<< "$have" || echo "$c"; done
}

if [ "$ACTION" = apply ] && [ "$DRY" = 0 ]; then
  curl -sSI --max-time 15 "https://$DOMAIN/" 2>/dev/null | grep -qi '^cf-ray:' \
    || die "https://$DOMAIN is not served through Cloudflare yet (no cf-ray header). Switch DNS first (docs/CLOUDFLARE.md)."
fi

for port in 80 443; do
  have4="$(current $port v4)"; have6="$(current $port v6)"
  if [ "$ACTION" = revert ]; then
    mapfile -t add4 < <(missing "$have4" 0.0.0.0/0)
    change authorize $port v4 "${add4[@]}"   # IPv4 only: the server has no public IPv6 address
    mapfile -t del4 < <(grep -xF -f <(printf '%s\n' "${V4[@]}") <<< "$have4" || true)
    mapfile -t del6 < <(grep -xF -f <(printf '%s\n' "${V6[@]}") <<< "$have6" || true)
    change revoke $port v4 "${del4[@]}"
    change revoke $port v6 "${del6[@]}"
  else
    mapfile -t add4 < <(missing "$have4" "${V4[@]}")
    mapfile -t add6 < <(missing "$have6" "${V6[@]}")
    change authorize $port v4 "${add4[@]}"
    change authorize $port v6 "${add6[@]}"
    grep -qxF 0.0.0.0/0 <<< "$have4" && change revoke $port v4 0.0.0.0/0
    grep -qxF ::/0 <<< "$have6" && change revoke $port v6 ::/0
  fi
done
[ "$DRY" = 1 ] && echo "dry run: nothing changed." || echo "done."
