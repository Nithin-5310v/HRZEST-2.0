#!/usr/bin/env bash
# Cloudflare edge (docs/CLOUDFLARE.md): let HTTP and HTTPS into the server's
# EC2 security group only from Cloudflare, so nobody can skip Cloudflare by
# connecting to the server's IP address. Run it wherever the AWS CLI is signed in.
#
#   bash scripts/host-hardening/cloudflare/aws_sg_cloudflare.sh --group-id sg-... [options]
#
#   --dry-run          print what --apply (or --revert) would change, change
#                      nothing; the default when neither is given
#   --apply            keep two managed prefix lists, cloudflare-ipv4 and
#                      cloudflare-ipv6, equal to ips-v4.txt / ips-v6.txt
#                      (created on the first run), allow 80 and 443 from them,
#                      then remove 0.0.0.0/0, ::/0 and the single-range rules
#                      an earlier version of this script added. Refused while
#                      --domain is not answered by Cloudflare yet (a cf-ray
#                      header), because the site would go dark. Re-run it when
#                      update_cloudflare_ips.sh reports new ranges.
#   --revert           the way back: open 80 and 443 to every IPv4 address
#                      again, then remove the Cloudflare rules (the prefix
#                      lists themselves stay; they cost nothing)
#   --domain D         the site to check before --apply (default hrzest.com)
#   --region R, --profile P   passed to the AWS CLI
#   --lists DIR        where ips-v4.txt and ips-v6.txt are (default: next to this script)
#
# The security group then shows five inbound rules: 80 and 443 from each
# prefix list, and SSH. Other rules (SSH from the admin's address) are never
# touched. A prefix list counts as its maximum size against the group's limit
# of 60 rules per address family, so the work goes port by port: the new
# rules for a port first, then the old ones for that port.
set -euo pipefail

GROUP=""
ACTION=apply
DRY=""
DOMAIN=hrzest.com
LISTS="$(cd "$(dirname "$0")" && pwd)"
AWSOPT=()
PL_NAME4=cloudflare-ipv4 PL_MAX4=20
PL_NAME6=cloudflare-ipv6 PL_MAX6=10
RULE_DESC=cloudflare-prefix-list
OLD_DESC=cloudflare   # single-range rules from the first version of this script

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
    -h|--help) sed -n '2,29p' "$0"; exit 0 ;;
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
[ "${#V4[@]}" -le "$PL_MAX4" ] && [ "${#V6[@]}" -le "$PL_MAX6" ] \
  || die "Cloudflare now has more ranges than the prefix lists hold ($PL_MAX4 / $PL_MAX6): raise PL_MAX4 / PL_MAX6"
for c in "${V4[@]}" "${V6[@]}"; do [[ "$c" =~ ^[0-9a-fA-F:.]+/[0-9]{1,3}$ ]] || die "not a CIDR: $c"; done

aws_() { aws "${AWSOPT[@]}" "$@" | tr -d '\r'; }
lines() { tr '\t' '\n' | sed -e '/^$/d' -e '/^None$/d'; }
run() {  # run <description> <aws args...>: print, and do it unless this is a dry run
  echo "$1"; shift
  [ "$DRY" = 1 ] || aws_ "$@" >/dev/null
}

# ── prefix lists ─────────────────────────────────────────────────────────────
pl_id() { aws_ ec2 describe-managed-prefix-lists --filters "Name=prefix-list-name,Values=$1" \
            --query 'PrefixLists[0].PrefixListId' --output text | lines; }
pl_wait() {  # until the list has finished creating or changing
  local st _
  for _ in $(seq 60); do
    st=$(aws_ ec2 describe-managed-prefix-lists --prefix-list-ids "$1" --query 'PrefixLists[0].State' --output text)
    case "$st" in *-complete) [ "$st" = delete-complete ] || return 0 ;; *-failed) die "prefix list $1: $st" ;; esac
    sleep 2
  done
  die "prefix list $1 is still $st"
}
pl_sync() {  # pl_sync <name> <IPv4|IPv6> <max> CIDR...: create or update; prints the id
  local name="$1" fam="$2" max="$3" id ver have c; shift 3
  local -a add=() del=() args=()
  id="$(pl_id "$name")"
  if [ -z "$id" ]; then
    for c in "$@"; do args+=("Cidr=$c,Description=cloudflare"); done
    echo "create prefix list $name ($fam, $# ranges, room for $max)" >&2
    if [ "$DRY" = 1 ]; then echo "<$name>"; return 0; fi
    id=$(aws_ ec2 create-managed-prefix-list --prefix-list-name "$name" --address-family "$fam" \
           --max-entries "$max" --entries "${args[@]}" --output text --query 'PrefixList.PrefixListId' \
           --tag-specifications "ResourceType=prefix-list,Tags=[{Key=Name,Value=$name},{Key=managed-by,Value=hrzest-cloudflare}]")
    pl_wait "$id"; echo "$id"; return 0
  fi
  have="$(aws_ ec2 get-managed-prefix-list-entries --prefix-list-id "$id" --query 'Entries[].Cidr' --output text | lines)"
  for c in "$@"; do grep -qxF "$c" <<< "$have" || add+=("Cidr=$c,Description=cloudflare"); done
  while IFS= read -r c; do
    [ -n "$c" ] && ! printf '%s\n' "$@" | grep -qxF "$c" && del+=("Cidr=$c")
  done <<< "$have"
  if [ "${#add[@]}" -eq 0 ] && [ "${#del[@]}" -eq 0 ]; then
    echo "prefix list $name ($id): up to date, $# ranges" >&2
  else
    echo "update prefix list $name ($id): +${#add[@]} -${#del[@]} ranges" >&2
    if [ "$DRY" = 0 ]; then
      ver=$(aws_ ec2 describe-managed-prefix-lists --prefix-list-ids "$id" --query 'PrefixLists[0].Version' --output text)
      args=(--prefix-list-id "$id" --current-version "$ver")
      [ "${#add[@]}" -gt 0 ] && args+=(--add-entries "${add[@]}")
      [ "${#del[@]}" -gt 0 ] && args+=(--remove-entries "${del[@]}")
      aws_ ec2 modify-managed-prefix-list "${args[@]}" >/dev/null
      pl_wait "$id"
    fi
  fi
  echo "$id"
}

# ── security group rules ─────────────────────────────────────────────────────
rule_ids() {  # rule_ids <port> <JMESPath condition>: inbound rule ids on that port
  aws_ ec2 describe-security-group-rules --filters "Name=group-id,Values=$GROUP" --output text \
    --query "SecurityGroupRules[?IsEgress==\`false\` && FromPort==\`$1\` && ToPort==\`$1\` && ($2)].SecurityGroupRuleId" | lines
}
revoke_ids() {  # revoke_ids <what> <id...>
  local what="$1"; shift
  [ $# -gt 0 ] || return 0
  run "revoke $what ($# rules)" ec2 revoke-security-group-ingress --group-id "$GROUP" --security-group-rule-ids "$@"
}

if [ "$ACTION" = apply ] && [ "$DRY" = 0 ]; then
  curl -sSI --max-time 15 "https://$DOMAIN/" 2>/dev/null | grep -qi '^cf-ray:' \
    || die "https://$DOMAIN is not served through Cloudflare yet (no cf-ray header). Switch DNS first (docs/CLOUDFLARE.md)."
fi

if [ "$ACTION" = apply ]; then
  PL4="$(pl_sync "$PL_NAME4" IPv4 "$PL_MAX4" "${V4[@]}")"
  PL6="$(pl_sync "$PL_NAME6" IPv6 "$PL_MAX6" "${V6[@]}")"
fi

for port in 80 443; do
  if [ "$ACTION" = revert ]; then
    if [ -z "$(rule_ids $port "CidrIpv4=='0.0.0.0/0'")" ]; then
      run "authorize tcp/$port from 0.0.0.0/0 (IPv4 only: the server has no public IPv6 address)" \
        ec2 authorize-security-group-ingress --group-id "$GROUP" \
        --ip-permissions "IpProtocol=tcp,FromPort=$port,ToPort=$port,IpRanges=[{CidrIp=0.0.0.0/0,Description=open}]"
    fi
    mapfile -t ids < <(rule_ids $port "Description=='$RULE_DESC' || Description=='$OLD_DESC'")
    revoke_ids "tcp/$port Cloudflare rules" "${ids[@]}"
    continue
  fi
  for pl in "$PL4" "$PL6"; do
    case "$pl" in "<"*) need=1 ;; *) need=0; [ -n "$(rule_ids $port "PrefixListId=='$pl'")" ] || need=1 ;; esac
    if [ "$need" = 1 ]; then
      run "authorize tcp/$port from prefix list $pl" ec2 authorize-security-group-ingress --group-id "$GROUP" \
        --ip-permissions "IpProtocol=tcp,FromPort=$port,ToPort=$port,PrefixListIds=[{PrefixListId=$pl,Description=$RULE_DESC}]"
    fi
  done
  mapfile -t ids < <(rule_ids $port "CidrIpv4=='0.0.0.0/0' || CidrIpv6=='::/0'")
  revoke_ids "tcp/$port from everyone" "${ids[@]}"
  mapfile -t ids < <(rule_ids $port "Description=='$OLD_DESC' && (CidrIpv4!=\`null\` || CidrIpv6!=\`null\`)")
  revoke_ids "tcp/$port single-range Cloudflare rules (replaced by the prefix lists)" "${ids[@]}"
done
[ "$DRY" = 1 ] && echo "dry run: nothing changed." || echo "done."
