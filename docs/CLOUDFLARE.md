# Cloudflare in front of hrzest.com (low-cost edge)

Cloudflare's **Free** plan as the outer firewall layer, in place of the AWS load balancer + WAF in
`infra/terraform/edge/` (about US$35-50 a month). It costs nothing and adds:

* DDoS protection at Cloudflare's edge, with no traffic limit
* Cloudflare's free managed WAF rules, Bot Fight Mode, a few custom rules and a rate-limit rule
* the server's own address is no longer the way in: 80/443 accept only Cloudflare
* one-click DNSSEC (OBS-03)

The layers behind it stay as they are ([FIREWALL.md](FIREWALL.md)): the EC2 security group, ufw +
nftables, nginx + ModSecurity (OWASP CRS) + rate limits, fail2ban and the app's own checks. Cloudflare
only removes the floods and the obvious bots before they reach AWS.

```text
visitor ─▶ Cloudflare (DDoS, managed rules, bots, rate limit) ─▶ security group (Cloudflare only)
        ─▶ ufw (Cloudflare only) ─▶ nginx + ModSecurity (real visitor IP from CF-Connecting-IP) ─▶ gunicorn
```

## What changes, and why each piece is needed

| Piece | Why |
|---|---|
| `install_nginx_waf.sh --cloudflare` | nginx takes the visitor's address from `CF-Connecting-IP`, but only when the connection comes from a Cloudflare range. Without it ModSecurity, the rate limits, fail2ban, the app's bans and the SOC console would all see Cloudflare's addresses |
| `harden_host_firewall.sh --mode cloudflare` | ufw lets 80/443 in only from Cloudflare's ranges |
| `cloudflare/aws_sg_cloudflare.sh --apply` | the same in the EC2 security group, through two managed prefix lists. Refuses to run until the site answers through Cloudflare |
| `install_fail2ban_web.sh --cloudflare` | a host-level ban cannot stop traffic that arrives from Cloudflare, so each ban is also sent to Cloudflare as an IP Access Rule |
| `cloudflare/update_cloudflare_ips.sh --install-timer` | refreshes the ranges weekly; if Cloudflare adds one, the unit fails and says what to re-run |
| the firewall agent with `HRZEST_FW_CF_*` (step 8) | console bans become Cloudflare IP Access Rules, and Cloudflare's blocks show in the SOC console's Firewall view |

The ranges are pinned in `scripts/host-hardening/cloudflare/ips-v4.txt` and `ips-v6.txt`
(from <https://www.cloudflare.com/ips/>).

## Runbook

Order matters. nginx and fail2ban learn about Cloudflare **before** the nameservers move: once
Cloudflare forwards the traffic, an nginx that does not know about it sees Cloudflare's addresses,
and a ban (fail2ban's or the app's) would then hit a Cloudflare address and every visitor behind it.
Trusting `CF-Connecting-IP` from Cloudflare's ranges changes nothing for visitors who still connect
directly. The firewall and the security group close **after** the move, or the site goes dark.

### 1. Cloudflare account and zone

1. Sign up at cloudflare.com, **Add a site** → `hrzest.com` → **Free** plan.
2. Check the DNS records it imported against Hostinger's list, one by one:
   * `A hrzest.com` and `A www` → the server's address, **Proxied** (orange cloud).
   * **Mail records stay DNS only** (grey cloud). Mail is Microsoft 365: the MX record
     (`…mail.protection.outlook.com`), the SPF TXT record (`include:spf.protection.outlook.com`), the
     `selector1._domainkey` and `selector2._domainkey` CNAMEs (DKIM), `autodiscover` and, once added,
     the `_dmarc` TXT record. A missing mail record stops mail; copy anything the import missed, and
     compare with the full zone on Hostinger's DNS page (records on other names are not guessable).
   * CAA records, if any, stay. Cloudflare adds its own certificate authorities for the edge
     certificate by itself.
3. Note the **Zone ID** (Overview page, right side).

### 2. Cloudflare settings (before switching nameservers)

* **SSL/TLS** → **Full (strict)**; Edge Certificates → Minimum TLS **1.2**, **Always Use HTTPS** on.
  Leave Cloudflare's HSTS off: nginx already sends HSTS.
* **SSL/TLS → Origin connection & post-quantum encryption**: leave both **Compliance requirements**
  unticked. "Post-quantum hybrid" makes Cloudflare offer the server only post-quantum key exchange,
  which the server's OpenSSL 3.0 does not have, so every request fails with **525** (seen 2026-12-04).
  The page said "Failed to save settings" and still saved, so reload it and check the boxes.
* **Turn off anything that rewrites pages**, because the site's Content-Security-Policy blocks injected
  scripts (and every blocked script is a CSP report): Scrape Shield → **Email Address Obfuscation off**;
  Speed → **Rocket Loader**, **Speed Brain** and **Cloudflare Fonts off**.
* **Speed → Settings → Protocol Optimization: HTTP/3 (with QUIC) off**, 0-RTT off. Some networks
  break QUIC (an office laptop got `ERR_QUIC_PROTOCOL_ERROR`); HTTP/2 is as fast for this site.
* **Bot Fight Mode: left off.** On the Free plan nothing can be exempted from it, so it may challenge
  the mobile app and Jenkins' `/healthz` deploy check. If you turn it on, test the app, a kiosk
  check-in and a Jenkins deploy straight away, and watch the CSP reports for
  `/cdn-cgi/challenge-platform/` (then turn off **JavaScript detections**).
* **Security → WAF → Custom rules** (the old AWS WAF's country rule, carried over):
  `(ip.geoip.country in {"CU" "IR" "KP" "RU" "SY" "VE"})` → **Block**.
* **Security → WAF → Rate limiting rules**: expression
  `(http.request.uri.path contains "login" and not http.request.uri.path contains "login-loader")`,
  more than 20 requests in 10 seconds from one IP → **Block** for 10 seconds. Every admin and
  employee page loads `static/login-loader.css` and `login-loader.js`, and a whole office shares one
  address, so a plain "contains login" would block busy offices. nginx's own login limits stay
  underneath.
* **Caching**: leave the default (static files by extension only, never HTML or `/api/`).
* **DNS → DNSSEC → Enable** two days after the nameservers have moved, then add the DS record at
  Hostinger. Resolvers may keep the old nameservers for up to 48 hours; a DS record while some of them
  still ask Hostinger (unsigned) makes the domain fail for their users.

### 3. Server, before the switch (over SSH, from the repository on the server)

```bash
cd /home/ubuntu/apps/HRZEST
# nginx: real visitor address from Cloudflare (re-runs the usual install, with backups and self-tests)
sudo bash scripts/host-hardening/install_nginx_waf.sh --domain hrzest.com --cloudflare
# fail2ban bans also go to Cloudflare. API token: My Profile → API Tokens → Create →
# "Zone > Firewall Services > Edit" for hrzest.com only. read -s keeps it out of the shell history.
read -rsp 'Cloudflare token: ' CF_API_TOKEN; echo; echo "length ${#CF_API_TOKEN}"; export CF_API_TOKEN
export CF_ZONE_ID=<zone id>
sudo --preserve-env=CF_API_TOKEN,CF_ZONE_ID bash scripts/host-hardening/install_fail2ban_web.sh --cloudflare --ignore <office CIDRs>
unset CF_API_TOKEN
```

Run the `read` line on its own. At `Cloudflare token:` paste the token **once** and press Enter;
nothing shows. A pasted line often ends with its own Enter, so if the prompt returns at once the
token was empty: run the line again. Never paste the token at the normal prompt, where it lands in
the shell history. `length` is the token's size (40 or 53 characters; double that means it was
pasted twice). The script asks Cloudflare whether the token works before it saves anything, and it
ends with `bans also go to Cloudflare` for each web jail.

Pass the same `--ignore` list as before (the office and admin addresses).

Check a ban end to end with a documentation address that never sends real traffic:

```bash
sudo fail2ban-client set hrzest-nginx-auth banip 203.0.113.99    # Cloudflare: IP Access Rule "fail2ban-hrzest-nginx-auth"
sudo fail2ban-client set hrzest-nginx-auth unbanip 203.0.113.99  # the rule disappears again
```

The script labels the rules `fail2ban-<jail>`. fail2ban's own default label, `Fail2Ban <jail>`,
has a space that breaks its unban (the rule stayed at Cloudflare for good), so delete any rule with
that old label by hand.

### 4. Switch the nameservers

At Hostinger, replace the nameservers with the two Cloudflare shows, and **clear the old ones**:
Hostinger's form keeps them in its extra fields. Check the registry, which must list only Cloudflare's:
`nslookup -type=ns hrzest.com a.gtld-servers.net`.

The zone turns **Active** a few minutes **before** its edge certificate exists, and until then
proxied names fail with a TLS handshake error (2026-12-04: Active 05:29 UTC, certificate 05:32). To
skip that gap, just before the switch set `A hrzest.com` and `A www` to **DNS only** and add a
proxied test record `A cf-check` → the server's address. Once `https://cf-check.hrzest.com` gets a
Cloudflare certificate (a 526 there is fine: the server's certificate does not name it) and
**SSL/TLS → Edge Certificates** shows the certificate Active, proxy `A`/`www` again and delete
`cf-check`. Then check: `curl -sI https://hrzest.com | grep -i cf-ray` prints a line.

### 5. Server, after the switch

First make sure nobody still reaches the server directly (old DNS caches): on the server,
`ss -Htn state established '( sport = :443 )'` should show only Cloudflare addresses and
127.0.0.1, and `https://hrzest.com/cdn-cgi/trace` in a customer office's browser shows Cloudflare's
trace lines (`fl=`, `colo=`). An HRZEST "not found" page there means their DNS still points at the
server: wait.

```bash
cd /home/ubuntu/apps/HRZEST
# host firewall: 80/443 only from Cloudflare. Add the options you normally use (--ssh-from, --egress ...).
sudo bash scripts/harden_host_firewall.sh --mode cloudflare --dry-run   # read it, then without --dry-run
# weekly refresh of Cloudflare's ranges
sudo bash scripts/host-hardening/cloudflare/update_cloudflare_ips.sh --install-timer
```

### 6. AWS security group (from a PC where the AWS CLI is signed in)

```bash
bash scripts/host-hardening/cloudflare/aws_sg_cloudflare.sh --group-id <sg-id> \
     --region ap-south-2 --profile <profile>            # preview
bash scripts/host-hardening/cloudflare/aws_sg_cloudflare.sh --group-id <sg-id> \
     --region ap-south-2 --profile <profile> --apply
```

`--apply` keeps two managed prefix lists, `cloudflare-ipv4` and `cloudflare-ipv6` (VPC → Managed
prefix lists), equal to `ips-v4.txt` and `ips-v6.txt`. The group then has five inbound rules: 80 and
443 from each list, and SSH, which is never touched. One rule per range would be 44 rules, too many to
read in the console. The script works port by port: first the new rules for a port, then `0.0.0.0/0`,
`::/0` and any single-range rules left by the script's first version (description `cloudflare`), so
the site stays up while it runs.

When Cloudflare adds a range (the weekly timer says so), update `ips-v4.txt` / `ips-v6.txt` and run
`--apply` again. It changes only the lists' entries; the rules stay as they are. Each list has room
for a few more ranges (20 IPv4, 10 IPv6). A prefix list counts as that maximum towards the group's
limit of 60 rules per address family, so don't raise it far.

### 7. Check

* `curl -sI https://hrzest.com` shows `cf-ray` and `server: cloudflare`.
* `curl -m 10 -kI https://<server-ip>/` from outside now times out.
* `sudo certbot renew --dry-run --cert-name hrzest.com` succeeds: Cloudflare passes
  `http://…/.well-known/acme-challenge/` through to the server without redirecting it.
* The SOC console and `/var/log/nginx/hrzest-access.json` show real visitor addresses, not
  Cloudflare's (`104.16.x`, `172.64.x`, `162.158.x` ...).
* `curl "https://hrzest.com/?q=<script>alert(1)</script>"` → 403 from ModSecurity.
* `sudo fail2ban-client status hrzest-modsec` lists the jail; after a test ban, Cloudflare →
  Security → WAF → Tools shows the IP Access Rule.
* The mobile app signs in and checks in (it calls `https://hrzest.com`; there is no certificate pinning).

### 8. The SOC console and Cloudflare (firewall agent)

Behind Cloudflare the host firewall only sees Cloudflare's addresses, so a ban made in the SOC console
stops a visitor only in the app, after the request has reached the server; and Cloudflare's own
blocks never show in the console. The firewall agent (`scripts/firewall_agent/`, [FIREWALL.md](FIREWALL.md))
connects the two:

* **Console bans go to Cloudflare.** Every ban in the console's list becomes an IP Access Rule labelled
  `hrzest-soc: <reason>` within about 15 seconds, and goes again when the ban is lifted or runs out.
  Rules made another way (fail2ban's `fail2ban-<jail>`, rules added by hand) are never touched, and an
  address one of them already blocks is not added twice. Cloudflare holds single addresses and ranges of
  exactly /16 or /24 (IPv4), /32, /48 or /64 (IPv6): a /20 becomes sixteen /24 rules, and a range it
  can't hold without blocking more than was banned (an IPv6 /80) stays app-only and is counted under
  *unexpressible* in the agent's status. At most `HRZEST_FW_CF_MAX_RULES` (1000) rules, newest bans first.
* **Cloudflare's firewall events come to the console.** Its blocks, challenges and logged matches (custom
  rules, the rate-limit rule, managed rules, IP Access Rules) are read once a minute from its GraphQL
  Analytics API and shown as the **Edge** layer in the Firewall view, about three minutes behind (the
  analytics arrive late). Allowed traffic is not counted.

API token: **My Profile → API Tokens → Create Token → Custom token**, zone `hrzest.com` only, with
**Zone → Firewall Services → Edit** (the bans) and **Zone → Analytics → Read** (the events). Restrict it to
the server's address under *Client IP Address Filtering* if you like. The fail2ban token can be edited to
add *Analytics → Read*, or make a second one for the agent.

The agent must already be installed ([FIREWALL.md](FIREWALL.md), Rollout step 5). On the server, once
this version of the code is deployed:

```bash
cd /home/ubuntu/apps/HRZEST
sudoedit /etc/hrzest/firewall-agent.env       # root-only (0600): add the two lines below
#   HRZEST_FW_CF_ZONE_ID=<zone id>
#   HRZEST_FW_CF_API_TOKEN=<token>
# Re-running the installer upgrades the agent in /opt/hrzest-fw, keeps these settings, restarts
# it and ends with its check, which asks Cloudflare whether the token can do both.
sudo bash scripts/firewall_agent/install_firewall_agent.sh --domain hrzest.com --app-env /home/ubuntu/apps/HRZEST/.env
```

Paste the token into the file in the editor, never on the command line. `check` ends with
`PASS Cloudflare: the token can manage IP Access Rules` and `PASS Cloudflare: the token can read firewall
events`; a `FAIL` names the permission that is missing. Then:

* SOC console → **Firewall**: the Edge tile counts Cloudflare's blocks; the agent's row under
  *Reporters* shows `cloudflare_blocklist: ok` and `edge: ok`.
* Ban a documentation address in the console (**Response → IP bans**, `203.0.113.99`, one hour): it
  appears in Cloudflare → Security → WAF → Tools → IP Access Rules as `hrzest-soc: …` within a
  minute, and disappears when you lift it.

`HRZEST_FW_CF_ENFORCE=false` or `HRZEST_FW_CF_EVENTS=false` turns either half off.

## Limits to know about

* Cloudflare ends a request after **100 seconds** (error 524). Reports or exports that take longer
  must run in the background.
* Free-plan uploads are capped at **100 MB** per request (the app's limits are far lower).
* Cloudflare decrypts the traffic to inspect it: list Cloudflare among the service providers on the
  `/privacy` page.
* Let's Encrypt renewals keep working through Cloudflare (HTTP-01 on port 80 is allowed from
  Cloudflare's ranges). A Cloudflare Origin CA certificate would also do, but is trusted only by
  Cloudflare.
* A stop/start of the EC2 instance changes its public address unless it has an Elastic IP. Behind
  Cloudflare that is only a DNS edit in Cloudflare (no visitor-side TTL), but SSH and scripts that use
  the address change too.

## Rollback

1. Cloudflare → DNS: set the `A` and `www` records to **DNS only** (grey cloud). Traffic goes straight
   to the server again within minutes.
2. `aws_sg_cloudflare.sh ... --revert` opens 80 and 443 to every IPv4 address again and removes the
   Cloudflare rules (the prefix lists stay; unused, they cost nothing). Without the CLI: EC2 → Security
   Groups → Inbound rules → add HTTP and HTTPS from `0.0.0.0/0`. Then
   `harden_host_firewall.sh --mode direct` (with your usual options).
3. `install_nginx_waf.sh --domain hrzest.com` (without `--cloudflare`) and
   `install_fail2ban_web.sh` (without `--cloudflare`); delete
   `/etc/fail2ban/jail.d/hrzest-web-cloudflare.local`, restart fail2ban, and delete the
   `fail2ban-*` IP Access Rules in Cloudflare.
4. Remove the `HRZEST_FW_CF_*` lines from `/etc/hrzest/firewall-agent.env`, restart
   `hrzest-fw-agent`, and delete the `hrzest-soc: …` IP Access Rules in Cloudflare.
