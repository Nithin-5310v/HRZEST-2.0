# Firewall layers

Every request to HRZEST passes up to five firewalls. Each one records what it refused, and all
of them report to one place: the SOC console's **Firewall** view (`/socperson`, Monitor →
Firewall). A ban made in the console reaches every layer that can enforce it within seconds.

```
 internet
    │
    ▼
 1  AWS edge        ALB + WAFv2: IP reputation, OWASP/SQLi/Linux/bad-input rules,      (optional, Terraform:
    (infra/terraform/edge)  per-IP rate limits, ban list, geo                        not deployed yet)
    │                VPC security groups (+ flow logs)
    ▼
 2  host firewall   ufw default-deny, [FW-DROP] logging, nftables ban list, sysctl     scripts/harden_host_firewall.sh
    │
    ▼
 3  nginx           TLS, methods, size/time caps, rate limits, ModSecurity + OWASP CRS  scripts/host-hardening/install_nginx_waf.sh
    │  fail2ban     bans repeat offenders at layer 2                                   scripts/host-hardening/install_fail2ban_web.sh
    ▼
 4  the app         IP + range bans, WAF signatures, header/scanner checks,            app_setup/security.py, utils/waf.py
                    account lockout, rate limits, ban review

 firewall agent (host service) ── reports 1-3 ──▶ app ──▶ SOC console ── ban list ──▶ agent ──▶ 1, 2
                                                   (4 records its own)
```

What runs where today: the EC2 host (Ubuntu 24.04) serves the site directly; layers 2-4 and the
agent are what this repository installs on it. Layer 1 is new infrastructure in front of the host;
the Terraform is ready but has not been applied (see [The AWS edge](#1-the-aws-edge)).

## How a ban travels

1. Something decides an address should be banned: an analyst (**Response → IP bans**, or **Ban
   review**), or, with `SOC_AUTO_BAN=true`, a detection.
2. It is written to `public.banned_ips` (one address) or `public.banned_cidrs` (a range, at most a
   /16 or IPv6 /32, never covering a private or never-ban range or the analyst's own address).
3. **The app** refuses that source on its next request (`_enforce_ip_ban`), except devices that have
   signed in from it before (see [Shared addresses](#shared-addresses-banning-a-device-not-an-office)).
4. **The firewall agent** fetches the list every 15 s (`GET /webhooks/firewall/blocklist`, signed) and
   - drops the source at **the host firewall** (nftables sets `inet hrzest_fw block4/block6`), and
   - at the edge, so it is refused before it reaches the server: with Cloudflare in front, as a
     **Cloudflare IP Access Rule** labelled `hrzest-soc` ([CLOUDFLARE.md](CLOUDFLARE.md), step 8);
     with the AWS edge, in **the AWS WAF block list**.
5. Lifting the ban in the console removes it everywhere the same way.

The agent never blocks a live SSH session's address or anything in `HRZEST_FW_NEVER_BLOCK`, so a
mistaken ban can't lock an administrator out of the host. "Trust" in Ban review (a customer office)
is copied to the edge's trusted list, which exempts the address from the edge's rate limits and
geo rule. Trusted addresses still go through every attack rule.

Detections in the other direction: fail2ban bans (layer 3) are reported to the console and wait in
**Ban review** as source *fail2ban (host)*, where an analyst can make a short host-level ban
platform-wide, or trust the address. Nothing becomes a platform-wide ban without a person, unless
`SOC_AUTO_BAN=true`.

## Shared addresses: banning a device, not an office

Everyone in an office reaches HRZEST from one public address: the router translates every PC and
phone behind it to the same IP. Banning that IP for one person's attack locks out the whole office.
A website can never see a device's hardware (MAC) address or its local Wi-Fi address
(192.168.x.x): routers drop both before a request leaves the building, and browsers and phones hide
them on purpose. So the app gives every device its own id (`utils/device_id.py`):

* **The device id.** On its first request a browser gets the cookie `hz_dev` and the mobile app gets
  the `X-HZ-Device` header (it stores it and sends it back). The value is signed with the app's
  `SECRET_KEY`, so it can't be forged, and it is hex and dots only, so it never looks like an
  attack to the WAF or ModSecurity.
* **Signed in.** Anyone can get a fresh id by clearing cookies, so an id alone proves nothing. Once
  a request on that device is authenticated (a website session or a mobile API token) the id is
  re-issued marked *signed in*. Each such device, the address it used, the account and the browser
  go into `public.device_sightings` (kept 90 days).
* **An IP ban no longer refuses devices that signed in from that address.** A device passes an
  address ban only if it has signed in from that very address before (under a range ban: from an
  address inside the range), per `public.device_sightings`. Devices that have not signed in there,
  including a signed-in id carried off to another address, and clients with no id at all (scripts),
  are refused as before. So the people who work from an office keep working while an address ban
  stops a scanner or a script. A device that has never signed in at the office (a new laptop) has
  to wait out the ban like any visitor.
* **A signed-in device that attacks is banned on its own.** Strikes (WAF blocks, rate-limit
  breaches) from a signed-in device count against that device, and its rate limits are its own
  bucket. Sign-in, sign-up, password and MFA pages are the exception: there every device keeps
  sharing its address's limits, as before, because each new sign-in mints a new signed-in id (a
  bucket per id would multiply password guesses), and a 429 there counts against the address, so a
  colleague throttled by someone else's flood of the sign-in form is never banned for it. Five
  strikes in 10 minutes ban **that device** for 15 minutes (`public.banned_devices`),
  wherever it goes, plus the address for the same 15 minutes *for devices that have not signed in*
  (banned by `system:device`), so clearing cookies doesn't shake the ban off. Unknown devices are
  still counted by address and go to Ban review, as before.
* **Offices stay off the edge.** The host firewall and Cloudflare see addresses only, where a ban
  would drop everyone in the office. An address that at least `SHARED_IP_MIN_ACCOUNTS` (2) different
  signed-in accounts used in the last `SHARED_IP_DAYS` (30) days is never put in the agent's
  blocklist, and neither is a `system:device` address ban; the app keeps enforcing both. The
  blocklist's `shared` list carries those addresses, and the agent writes them (with the trusted
  ones) to `/run/hrzest-fw/shared.txt`, which the fail2ban jails' `ignorecommand`
  (`/usr/local/sbin/hrzest-shared-ip`) reads, so fail2ban doesn't ban an office either.
  ModSecurity still refuses every attack request on its own.

The SOC console shows both sides: **Response → IP bans** lists blocked devices with the network
address each was last seen at, and **Lookup** on an address lists the signed-in devices seen there,
each with a *Block device* button. Security events carry the device id (`device`,
`device_signed_in`) next to the address.

Limits: a device that never signs in can't be told apart from others at its address (that is what
"signed in" protects against: ids anyone can mint), and nginx's own per-IP rate limits (`hzwaf_*`)
still count an office as one client; they only slow a flood, they don't ban.

## The SOC console's Firewall view

Monitor → **Firewall** shows, for the last 1 h / 24 h / 7 d / 30 d:

* per layer: requests or packets blocked (and, at the edge, allowed: from the WAF's own counter);
* blocked over time, by layer; the most-blocked sources and the rules that fired most;
* **Reporters**: when each reporter (the app, each host's agent) last reported and the state of
  each layer it watches. A layer that stops reporting is shown as *not reporting* after 10 minutes,
  never as a reassuring zero;
* recent decisions, filterable by layer, decision and address. Each opens with what was recorded
  (rule, path, port, country as the edge saw it) and a one-click ban.

The view follows the console's genuine-activity rules: decisions about the server's own or private
addresses and your `SOC_TEST_CIDRS` are left out and counted separately.

What is stored (`att_master.firewall_events`, 90 days by default): one row per decision, or per
repeated decision within a few seconds (`hits` carries the count). Never request headers, cookies or
bodies. Attacker-supplied text (paths, rule messages) is stored as text and shown as text only.

**Allowed traffic is counted only at the edge**, from the WAF's metrics. Recording every accepted
packet or request in the app's database would be the wrong tool: those stay in nginx's access log
(`/var/log/nginx/hrzest-access.json`) and in CloudWatch (VPC flow logs with `ALL`).

## Rollout

Order matters: each step works on its own, and nothing here needs the AWS edge.

1. **App.** Merge and deploy as usual (develop → main → Jenkins approval). New tables are created at
   start-up. Then, in the server's `.env`:
   `FIREWALL_AGENT_SECRET=<48 random characters>` (the installer in step 5 can generate and add it),
   and restart `hrzest`.
2. **Host firewall** (as root on the host, from the checkout):
   ```bash
   sudo bash scripts/harden_host_firewall.sh --dry-run     # read it
   sudo bash scripts/harden_host_firewall.sh
   ```
   Keeps HTTP/HTTPS open and SSH reachable (rate-limited; the security group still decides who).
   `--ssh-from <your /32>` restricts SSH here too; `--no-ssh --i-am-on-ssm` closes it once you use
   SSM Session Manager. It refuses any option that would cut off the SSH session it runs in.
3. **nginx + ModSecurity**:
   ```bash
   sudo bash scripts/host-hardening/install_nginx_waf.sh --domain hrzest.com --dry-run
   sudo bash scripts/host-hardening/install_nginx_waf.sh --domain hrzest.com
   ```
   This **replaces `/etc/nginx/sites-available/hrzest`** (the file was never in the repository; the
   installer backs it up and restores it if `nginx -t` fails) with
   `scripts/host-hardening/nginx/hrzest-site.conf`, which includes the www redirect (OBS-09). Check
   the old file for anything the new one lacks before running it, or use `--no-site` to keep your
   file and add the printed lines to it yourself.
   ModSecurity starts **blocking**. If a legitimate request is refused:
   `--engine DetectionOnly` (logs, blocks nothing) at once, then add a narrow exclusion
   (`/etc/nginx/modsec/local-before-crs.conf` now; `hrzest-before-crs.conf` in the repository for good)
   and switch back.
4. **fail2ban web jails**: `sudo bash scripts/host-hardening/install_fail2ban_web.sh --ignore <office CIDRs>`.
5. **Firewall agent**:
   ```bash
   sudo bash scripts/firewall_agent/install_firewall_agent.sh --domain hrzest.com --app-env /home/ubuntu/apps/HRZEST/.env
   sudo systemctl restart hrzest     # if it added FIREWALL_AGENT_SECRET
   ```
   It runs `hrzest_fw_agent.py check` at the end. The Firewall view's Reporters table should show
   the host as *reporting* within a minute.
6. **The AWS edge**, when you decide to: [infra/terraform/edge/README.md](../infra/terraform/edge/README.md).

Rollback, per layer: `ufw disable` (or restore `/etc/ufw/*.hrzest-fw.bak`); the nginx installer's
backups are in `/etc/nginx/hrzest-backups/<time>/`; `rm /etc/fail2ban/jail.d/hrzest-web.local && systemctl reload fail2ban`;
`systemctl disable --now hrzest-fw-agent && nft delete table inet hrzest_fw`.

## The layers

### 1. The AWS edge

`infra/terraform/edge/`: an Application Load Balancer with an ACM certificate, a WAFv2 web ACL,
least-privilege security groups (load balancer → app only; app reachable only from the load balancer;
an optional RDS group), VPC flow logs and WAF logs to CloudWatch, and the instance role (SSM Session
Manager + exactly what the agent needs). Rules, in order: ban list; trusted label; per-IP rate limits
on sign-in (300 / 5 min), payroll (600 / 5 min) and everything (6000 / 5 min); optional geo; AWS
managed IP reputation, Common (OWASP Top 10), Known bad inputs, SQLi and Linux rule groups.

It is **not deployed**. It changes how traffic reaches production (DNS moves to the load balancer)
and adds monthly cost, so applying it is a decision, with a runbook. Notably the apex `hrzest.com`
can't point at a load balancer from Hostinger DNS (no alias records): DNS has to move to Route 53,
which also solves DNSSEC (OBS-03).

**Low-cost alternative:** Cloudflare's Free plan in front of the same host, with no load balancer and
no monthly cost: [CLOUDFLARE.md](CLOUDFLARE.md). The host scripts support it with
`install_nginx_waf.sh --cloudflare`, `harden_host_firewall.sh --mode cloudflare` and
`install_fail2ban_web.sh --cloudflare`, and the firewall agent connects it to the SOC console
both ways (Cloudflare's events in, console bans out): CLOUDFLARE.md step 8.

### 2. Host firewall (`scripts/harden_host_firewall.sh`)

ufw with deny-incoming / deny-routed defaults; HTTP, HTTPS and SSH as configured
(`--mode edge --web-from <VPC CIDR>` once the load balancer is in front). Optional restricted egress
(DNS, NTP, DHCP, HTTP(S), mail submission only) blocks reverse shells and exfiltration on other ports.
Every dropped packet is logged, rate-limited, as `[FW-DROP]` (and `-FWD`, `-OUT`, `-BL`, `-DOCKER`)
to `/var/log/ufw.log`. An nftables table holds the ban list the agent fills. Kernel hardening:
SYN cookies, reverse-path filtering, no ICMP redirects or source routing, martian logging.

Docker is not used on this host. If it is ever installed, the script adds a `DOCKER-USER` guard:
Docker's NAT rules otherwise publish container ports around ufw.

`scripts/host_hardening.sh` is the different script for the rootless-Podman container stack
(it adds 80→8080 redirects that would break this bare-metal host). `harden_host_firewall.sh` refuses
to run where that script's redirects are present.

### 3. nginx, ModSecurity, fail2ban

`install_nginx_waf.sh` installs Ubuntu's ModSecurity v3 module, OWASP CRS **4.30.0** (pinned by
SHA-256, checked against the CRS signing key when pinned), and:

* TLS 1.2/1.3 with 256-bit AEAD suites only; HSTS on nginx's own responses (the app sends it on its
  own; nothing is sent twice); OCSP stapling when the certificate supports it (Let's Encrypt
  certificates no longer carry an OCSP responder, so with them there is nothing to staple);
* methods `GET HEAD POST PUT PATCH DELETE OPTIONS` only; 20 MB bodies; slow-client timeouts;
* per-IP rate limits on sign-in, payroll and everything (`hzwaf_*` zones);
* CRS at paranoia level 1, anomaly threshold 5, blocking. This app's exclusions
  (`modsecurity/hrzest-before-crs.conf`): passwords/PINs/OTPs never inspected; sign-in identifiers on
  sign-in routes (the app answers injection-shaped usernames like wrong passwords); the signed session
  cookie; passkey payloads; check-in and profile photos sent as `data:` URIs; the SOC console's API
  (detection only). XML request bodies are refused: nothing in the app reads XML;
* a JSON audit log of refusals (`/var/log/nginx/modsec/audit.json`): address, time, method, URI and
  every rule that matched, never headers or bodies (ModSecurity v3 cannot redact Cookie or
  Authorization, so the headers part is not written at all).

Why CRS 4.30.0 rather than the 4.25.x LTS line: 4.25.2 uses a rule syntax (`XML://@*`) that Ubuntu
24.04's libmodsecurity 3.0.12 cannot load. Load any newer CRS with `nginx -t` first (the installer
does, and rolls back if it fails).

fail2ban jails: `hrzest-modsec` (5 ModSecurity refusals in 10 min → 1 h, growing for repeat
offenders), `hrzest-nginx-limit` (120 rate-limit refusals in 10 min → 15 min), `hrzest-nginx-auth`
(30 failed API sign-ins in 10 min → 1 h). Thresholds are high because customers share office and
mobile-network addresses, and no jail bans an address listed in `/run/hrzest-fw/shared.txt`
(offices several signed-in accounts share, and trusted addresses; written by the agent). Behind the AWS edge a host-level ban does not stop web traffic (it arrives
from the load balancer), so there the Ban review step is what makes it effective.

### 4. The app

Already in place before this change: IP bans, the signature WAF (`utils/waf.py`), account lockout,
Flask-Limiter, the honeypot, detections and Ban review. Added here:

* **range bans** (`public.banned_cidrs`) enforced per request, and manageable in the console;
* **header inspection**: JNDI/Log4Shell lookups in any header, injection shapes in `User-Agent` and
  `Referer`, and attack tools that name themselves in `User-Agent` (sqlmap, nikto, nuclei, …;
  `WAF_BLOCK_SCANNER_UA=false` turns that one off). Decoy paths are left to the honeypot;
* every refusal (ban, WAF, scanner, rate limit) recorded as an `app` firewall event, aggregated per
  worker before one insert so a flood doesn't become database load;
* the signed agent channel and the Firewall view.

## Settings

App (`.env`):

| Variable | Default | Purpose |
|---|---|---|
| `FIREWALL_AGENT_SECRET` | unset | Shared with the agent (32+ characters). Unset: both agent endpoints answer 404. |
| `FIREWALL_EVENT_RETENTION_DAYS` | 90 | How long firewall decisions are kept. |
| `FIREWALL_REPORTER_STALE_MINUTES` | 10 | When a silent reporter is shown as not reporting. |
| `FIREWALL_FAIL2BAN_REVIEW_MINUTES` | 60 | Suggested ban length when a fail2ban ban is raised for review. |
| `WAF_BLOCK_SCANNER_UA` | true | Refuse requests from tools that name themselves in User-Agent. |
| `SHARED_IP_MIN_ACCOUNTS` | 2 | Different signed-in accounts that make an address "shared" (an office): kept off the host firewall, Cloudflare and fail2ban. |
| `SHARED_IP_DAYS` | 30 | How far back a signed-in device's sighting counts for that. |

Agent (`/etc/hrzest/firewall-agent.env`): see
[firewall-agent.env.example](../scripts/firewall_agent/firewall-agent.env.example).

## Limits to know about

* **Tested in containers, not on the server.** Every host script and config was run on Ubuntu 24.04
  in containers: the nginx/ModSecurity layer against legitimate and hostile requests, fail2ban
  producing real nftables bans, ufw converging between modes and dropping real packets, the agent
  carrying each layer's real log lines to a stand-in app that checks signatures with the app's own
  code. The edge was checked with `terraform validate` only: AWS managed rules can't be run locally,
  which is why the runbook starts them in count mode.
* **CRS false positives** depend on real traffic. The exclusions cover every request shape found in
  the code (credentials, photos, passkeys, signed cookies, CSP reports, the SOC console). Watch the
  Firewall view's Proxy WAF layer for the first days; `--engine DetectionOnly` is the fast way back.
* **A ban at the host stops web traffic only in direct mode.** Behind the load balancer the edge's
  block list does that; the host ban list then protects SSH and anything else reaching the host directly.
* The agent posts to the local nginx and so through ModSecurity; reports carry attacker text
  base64-encoded so they are not themselves refused.
* Company-level ban lists (older rows in a tenant's own `banned_ips`) stay app-only: the edge and
  host can't tell companies apart.
