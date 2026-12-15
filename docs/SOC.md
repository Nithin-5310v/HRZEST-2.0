# SOC console (`/socperson`)

A standalone security-operations console for the platform operator. It reads what the
product already records about attacks and abuse, lets an analyst investigate and respond,
and analyses raw logs. It is **not** linked from any other dashboard: you reach it by
typing `https://<host>/socperson`.

## Genuine activity only

Every number, chart and list shows only what HRZEST itself recorded about real activity.
Nothing is sample data, and no address is looked up at an outside service (locations come
from a database file on the server: see [IP locations](#ip-locations)). Three kinds of
recorded event are left out everywhere at once (`utils/soc_scope.py`):

* **The server's own traffic**: events whose address is loopback, private, CGNAT or
  link-local (the app itself, its proxy or container gateway, a LAN).
* **The console's own use**: analysts signing in and acting here, and any console event from an
  address that has signed in. Strangers probing `/socperson` stay visible: that is an attack.
  The console's own record of itself is **Users & audit**.
* **Your own testing**: addresses, accounts and companies listed in `SOC_TEST_CIDRS`,
  `SOC_TEST_ACCOUNTS` and `SOC_TEST_COMPANIES`.

The Overview says how many events each rule left out. If most recorded events come from a
private address, it also warns that the app is seeing its proxy instead of real visitors
(fix `TRUSTED_PROXY_HOPS`). Not filtered: the audit-chain check (it must see every row), bans
and cases (enforcement and decisions, not activity), and the Loki view (raw shipped logs).

## Daily summary email

Every morning (08:00 Asia/Kolkata by default) everyone in `SOC_LOGIN_EMAILS` gets one email
covering the last 24 hours (`utils/soc_digest.py`):
* the threat level and the Overview numbers, with total events against the day before,
* which detection rules fired and how often, and the busiest source addresses,
* what is waiting in **Ban review** and for how long (nothing is banned until someone decides),
* open cases, and how many events the genuine-activity rules left out.

It is sent on quiet days too, so a summary that stops arriving is itself a warning. Account
names and event details are left out: email is outside the console's network allow-list and
sign-in. It needs working SMTP; with `APP_URL` set it links to the console. Disabled accounts
are skipped. `SOC_DIGEST=off` turns it off; `SOC_DIGEST_HOUR` moves it.

## Getting in

There are no default accounts. Sign-in is an emailed one-time code followed by your password,
which you set yourself the first time, and only the addresses you list on the server can get a code.
Once in, you can add a passkey and sign in with that instead (see *Passkeys* below).

**Before going live (and after any change to the server's `.env`)**, run on that server:

```
python scripts/soc_preflight.py        # add --db if email is set in the app's settings, not .env
```

It reports every setting the console depends on as PASS / WARN / FAIL with the fix (the app
starting at all, who can sign in, the network allow-list, email, alerts, the
proxy setting, the external dashboard), using the app's own rules, and never prints a secret or
an address. Exit code 1 means something would lock you out: fix it before approving the release.

1. In the server's `.env`, list who may sign in and allow your networks, then restart:

   ```
   SOC_LOGIN_EMAILS=you@example.com
   SOC_ALLOWED_CIDRS=203.0.113.0/24
   ```

   Each entry may name a role: `you@example.com, ana@example.com:analyst, ops@example.com:viewer`.
   No role means `admin`. Keep the addresses in `.env`, not in the repository.
2. Open `/socperson/login`, enter your address, and enter the 6-digit code from the email.
   Codes last 10 minutes, work once, and at most one is sent per minute ("Send a new code").
3. Then enter your password. **The first time there is none yet: you choose one right there**
   (12 characters or more, typed twice) and you are in. The console stays closed until this
   step is done, and a wrong password counts toward the same lockout as a wrong code (5 in a
   row locks the account for 15 minutes).
4. The account is created on your first sign-in; its role always follows `SOC_LOGIN_EMAILS`.

Any address gets the same "check your email" screen, so the form does not reveal who is
authorised; addresses that are not listed simply never receive a code. Email must work:
without SMTP the code is sent nowhere (with `APP_ENV=development` only, it is written to the
application log so the flow can be tried locally).

Passwords are stored only as Argon2id hashes (`utils/auth.py`). The step after the code can only
*set* a password when the account has none, never replace one, so someone who gets into a listed
inbox still cannot get past a password that is already set. The flip side: whoever completes the
first sign-in after the email code chooses the password, so sign in yourself soon after listing
an address (and soon after a reset).

**Forgot your password:** another admin uses **Users & audit → Reset password**, which also ends
every open session of that person; you set a new password at your next sign-in, after the code.
**Sole admin:** on the server, `python scripts/soc_reset_password.py you@example.com` does the same
(and clears a lockout). **Left signed in somewhere?** **Sign out everywhere** (bottom of the
sidebar) ends your sessions in every browser.

**Passkeys.** **Passkeys** (bottom of the sidebar) lists the passkeys that can sign you in and
adds one: your device asks for its screen lock or fingerprint, and you name it ("Work laptop").
Adding works only in the first 10 minutes after you sign in, and each person can have up to 10.
After that, **Sign in with a passkey** on the sign-in page's first screen opens the console
with no emailed code and no password. A passkey works only on this console's own address. It
still needs your address in `SOC_LOGIN_EMAILS`, an active account that is not locked, and an
allowed network, and a failed one counts toward the same lockout. Remove a passkey from the same
drawer; for a lost or stolen device an admin uses **Users & audit → Remove passkeys**. Passkeys
from the console's old step after the code (removed in November 2026) are retired on upgrade:
add a new one if you want it.

Accounts from the earlier username + password + authenticator login keep their role and history,
but their old password and authenticator are voided on upgrade: you set a new password at your
first sign-in.

To remove someone, take their address out of `SOC_LOGIN_EMAILS` and restart: their open session
ends on its next request. **Users & audit → Disable** is the immediate switch that needs no restart.

## Roles

| | viewer | analyst | admin |
|---|:-:|:-:|:-:|
| Overview, events, alerts, traffic, health, lookups, cases (read), tenants, posture, detections | ✔ | ✔ | ✔ |
| Open / update cases, add notes | | ✔ | ✔ |
| Ban / unban IPs, decide Ban review items, revoke sessions | | ✔ | ✔ |
| Log analysis, CSV export, audit-chain verification, Loki search | | ✔ | ✔ |
| Sign out everyone (every company session and API token) | | | ✔ |
| Disable / enable / unlock SOC accounts, reset passwords, remove someone's passkeys, read the SOC audit trail | | | ✔ |

Viewers never receive raw session identifiers. A role change in `SOC_LOGIN_EMAILS`, removal
from it, deactivation, a password reset or "Sign out everywhere" ends that user's console sessions
on their next request.

## Settings (`.env`)

| Variable | Default | Purpose |
|---|---|---|
| `SOC_LOGIN_EMAILS` | unset | Who may sign in: comma-separated addresses, each optionally `:viewer`, `:analyst` or `:admin` (default `admin`). Unset means nobody can sign in. |
| `SOC_ALLOWED_CIDRS` | unset | Comma-separated CIDRs allowed to reach `/socperson`. Others get a plain 404. A malformed value denies everyone. **Unset, the console is closed everywhere except `APP_ENV=development`**; `0.0.0.0/0,::/0` opens it to every address on purpose. |
| `SOC_IDLE_MINUTES` | 15 | Sign-out after this long without a user action (background refresh does not count). At the limit the page ends the session on the server, not only in the browser. |
| `SOC_SESSION_HOURS` | 8 | Absolute session lifetime. |
| `LOKI_URL` | unset | Shows the **Logs** tab (read-only LogQL); while unset the tab is hidden. Read from the environment only, never from a request. |
| `SOC_LOG_MAX_MB` | 5 | Largest log the analyser accepts. |
| `SOC_TEST_CIDRS` | unset | Addresses / ranges you test from (office, VPN, CI); their events are left out of every view. |
| `SOC_TEST_ACCOUNTS` | unset | Identifiers you test with (usernames, emails, employee IDs); left out of every view, including attendance punches and risky sessions. |
| `SOC_TEST_COMPANIES` | unset | Company URL slugs used only for testing; left out of every view, including Tenant activity, Attendance fraud and sessions. |
| `SOC_DIGEST` | on | `off` stops the daily summary email. |
| `SOC_DIGEST_HOUR` | 8 | Hour (0–23, Asia/Kolkata) the daily summary is sent. |
| `HTTP_TELEMETRY` | on | `off` stops counting requests for the **Traffic** view and the `http_error_spike` detection. |
| `HTTP_TELEMETRY_RETENTION_DAYS` | 14 | How long per-minute request counts are kept (purged nightly at 03:40). |
| `HEALTH_RETENTION_DAYS` | 30 | How long the per-minute server / database readings for the **Health** view are kept (purged nightly at 03:50). |
| `GEOIP_DIR` | `instance/geoip` in the checkout | Folder holding `city.mmdb` and `asn.mmdb` for [IP locations](#ip-locations). `GEOIP_CITY_DB` / `GEOIP_ASN_DB` name either file directly instead (e.g. MaxMind GeoLite2 files). No files, no locations. |
| `SOC_AUTO_BAN` | false | `true` bans automated detections at once (the old behaviour) instead of queueing them in **Ban review**. Leave off when an analyst watches the queue: customers often share one office or mobile-network address. |

## What each view shows

Every number is a count, time or state as recorded; where the console draws a conclusion (the threat level, a log-analysis score) it shows how. An event counts for the address it is about: usually whoever made the request, but a TCP-decoy hit, a ban review and a detection are about the address the honeypot, the WAF or the rule named, not the honeypot container or scheduler that wrote them.

* **Live feed** – while a console tab is open and visible, the browser keeps a Server-Sent Events connection to `/socperson/api/stream` (`utils/live_feed.py`). Each answer is short and ends with `retry: 5000`, so the browser reconnects every five seconds and sends the last event id it saw: new events, the header status and the *Right now* numbers arrive within seconds, and no worker thread is ever held open. It does not count as activity for the idle sign-out, stops while the tab is hidden, and falls back to polling every 30 seconds where EventSource is unavailable. The header shows *Live* while it is connected and the view on screen refreshes; when that view's own refresh fails it shows *Refresh failed* and how old the data on screen is, until a refresh succeeds.
* **Overview** – a *Right now* strip updated by the live feed (failed sign-ins and alerts in the last hour and 24 hours, 401 / 403 answers in the last hour from the request telemetry, IPs banned now -- addresses, ranges and companies' own lists, as the Response view counts them, with a note when a company's list could not be read --, open cases), then KPIs, events over time by severity, the busiest sources and accounts, the latest alerts and the MITRE ATT&CK techniques observed. The *threat level* is rule-based and lists its reasons.
* **Alerts** have a status: *new* until someone **acknowledges** one (they are on it), then **closed** when it is handled; **reopen** puts it back to new. The list opens on the alerts not yet closed and filters by status; each row offers the next step, the event drawer every step with who and when, and *Acknowledge the N new alerts shown* takes a burst at once. Every change is in the SOC audit trail (`att_master.soc_alert_states`; the events themselves are never changed). The header badge counts the new alerts of the last 7 days. An ERROR-level detection also opens a case, *Detection: <rule>* (one open case per rule; when it fires again the case gets a note, at most every 10 minutes).
* **Alerts / Events** – as soon as the live feed brings events that match the filters, the list says how many arrived and offers to show them (it never reshuffles under you); search and filter `security_events` (text, level, area, IP, account, tenant); open any event for its fields, related activity from the same source/account, its audit-chain hash and ATT&CK mapping; open a case or ban the source from there.
* **Traffic** – every request the app answered, counted per minute by route pattern (`/view_payslip/<emp_id>/...`, never the raw URL), method, status and company (`utils/http_telemetry.py`): requests and 4xx / 5xx over time, the 95th-percentile response time, counts per status code, and per route the request count, 50th / 95th / 99th percentile and slowest time and its 401 / 403 / 404 / 429 / 5xx answers. Response times come from a histogram, so they are shown as upper bounds ("≤ 250 ms"). Each worker writes its counts once a minute: with nothing written yet the view says *No telemetry recorded yet*, and if no worker has written for 3 minutes it says *Source offline* with the time of the last write. This console's own requests, static files and health checks are left out.
* **Health** – readings taken once a minute (`utils/health_telemetry.py`) from three sources: the **server** (CPU busy %, load average, memory and swap, uptime, disk use of the root and app filesystems), **PostgreSQL** (round-trip time of `SELECT 1`, connections against `max_connections`, active and idle-in-transaction sessions, the longest running query and open transaction, waiting locks, database size, commits / rollbacks per minute, deadlocks and cache-hit ratio) and the **app service** (how long the service and the snapshot's worker have been up, worker memory and threads), with trends over the window. CPU, memory, load and uptime need Linux `/proc`; on another OS the view says which readings could not be taken. Each source shows *No telemetry recorded yet* before its first reading, *Source offline since …* when its newest reading is over 3 minutes old, and the kind of failure (never its message) when a reading failed. Session states in PostgreSQL are only complete when the app's database role can read all statistics (`pg_read_all_stats`); the view says when it cannot.
* **Lookup** – everything recorded about an IP or an account: what it did, who/what it touched, paths requested, recent events, and whether it is banned (on the platform list or a company's own list, lifted from the list it is on). For an IP, **Devices at this address**: each signed-in device seen there (device id, account, browser, first and last seen), so the people behind one office address are told apart, with **Block device** to ban one of them alone ([FIREWALL.md](FIREWALL.md#shared-addresses-banning-a-device-not-an-office)). For an IP, a **Location** card: place, coordinates, the network that owns the address (AS number, name, address block) and which database said so, as of when.
* **Log analysis** – drop in an nginx/Apache access log, JSON lines (including this app's own) or sshd/auth log. Finds SQL injection, XSS, path traversal, command injection, SSRF, scanner user agents, sensitive-file probes, login brute force, credential stuffing, "possible success after many attempts", path enumeration, request floods and 5xx spikes; scores each source (points per kind of finding, shown on hover) and recommends block/watch; exports IOCs and can ban every recommended public address in one step. In the platform's own events only refused sign-ins count as attempts (a sign-in that worked is never guessing), so an office where many people sign in is not taken for credential stuffing. Times in a report are UTC. Nothing is stored.
* **Logs (Loki)** – optional LogQL search of shipped logs, shown only when `LOKI_URL` is set (without it the tab is left out and `#/logs` opens Overview). It starts from `{app="hrms"} |= "security_event"`, the label both log pipelines in `observability/` put on every line; other fields are filtered with `| json` (`{app="hrms"} | json | ip="203.0.113.9"`). Lines are shown as plain text with the date and time in your time zone. A query Loki can't parse shows Loki's own reason; metric queries (`count_over_time`, `rate`) are refused, since the view lists lines.
* **Firewall** – block / allow decisions from every firewall layer: the edge (Cloudflare's firewall events, or the AWS WAF and VPC flow logs once that edge exists), the host firewall, nginx + ModSecurity, fail2ban and the app's own guards, with each reporter's heartbeat so a layer that goes quiet shows as *not reporting*. A layer no agent reads shows *Not reported* (–), never a green zero; with Cloudflare in front its events arrive once the firewall agent has the zone and an API token ([CLOUDFLARE.md](CLOUDFLARE.md), step 8). Allowed traffic is counted at the edge only. See [FIREWALL.md](FIREWALL.md).
* **Cases** – open / investigating / contained / resolved / false positive, assignee, notes timeline.
* **Ban review** – addresses the WAF (repeated attack payloads), the rate limiter (repeated 429s), the HTTP/TCP honeypots and fail2ban on the host (reported by the firewall agent) want banned. Nothing is banned automatically: each address waits here with its source, latest reason, hit count and a suggested duration, and an analyst chooses **Ban** (for a chosen time, through the same path and guards as a manual ban), **Dismiss** (false positive; the next detection re-opens it) or **Trust** (known-good address such as a customer office or an authorised scanner; further detections only add to its hit count until the trust ends). Dismissing or trusting an address that is banned lifts the ban, and lifting a ban anywhere else marks its review dismissed, so *Banned* lists only addresses that are. The offending requests themselves are still rejected. Every decision is in the SOC audit trail. `SOC_AUTO_BAN=true` restores immediate bans, still listed here.
* **Response** – current IP and range bans (add, lift; a range in CIDR form, at most a /16 or IPv6 /32; an IP ban doesn't refuse devices that signed in from that address before), **blocked devices** (device id, the network address it was last seen at, account, browser; lift), every **signed-in** company session across tenants (account, browser, network, when it signed in and was last active; revoke), and risky sessions across tenants (revoke). A platform-wide ban is also enforced at the host firewall and at the edge (a Cloudflare IP Access Rule, or the AWS WAF), within seconds (the firewall agent, [FIREWALL.md](FIREWALL.md)), except on an address several signed-in accounts share (an office): there it stays in the app, which can still let the office's signed-in devices through. An address is stored in the form the app compares (lower-case IPv6, an IPv4-mapped address as IPv4), whatever way it was typed. A ban on one of your own `SOC_TEST_CIDRS` addresses is listed (so it can be lifted) and marked *your testing*, but not counted among active bans here or on the Overview. Your test accounts never take a place in the sessions list, and the page says when it shows only the newest 200.
  **Locked accounts** lists every company account the sign-in lockout is holding (`utils/auth.py`: 4 wrong passwords in a row lock it for 15 minutes; the website and the employee app count separately). Only a successful sign-in resets the count, so once a lock runs out the next wrong password locks the account again at once: those accounts stay listed, as *re-locks on next wrong password*, for 7 days after their last attempt. Opening one shows the evidence to check before unlocking: its failed sign-ins over the last 7 days grouped by source address, and for each address whether the account has signed in successfully from there before (`known_login_ips`). The event log stores sign-in names masked, so when another name in the same company masks the same way the drawer says so. **Unlock** (analyst) needs a reason, clears the account's failures on the website and in the app exactly as a successful sign-in would, leaves the password unchanged, and is recorded in the audit trail as `unlock_account` with what it cleared.
  **Sign out everyone** (admin, on the Signed in tab) ends every company session and API token (web and mobile app) issued before that moment, in every company, on its next request; people sign in again as usual and console sessions are not affected (`utils/session_cutoff.py`; other workers pick it up within 5 seconds). The tab shows when it was last used and by whom. If the console is out of reach, `python scripts/sign_out_everyone.py --yes` on the server does the same, recorded in the audit trail as `cli`.
* **Tenant activity**, **Attendance fraud** – per-company counts as recorded (events, alerts, unacknowledged duplicate-signup alerts; most alerts first) and punch-integrity signals (mock location, replayed photos, shared devices, liveness failures), counted over every punch in the window, with punches by your `SOC_TEST_ACCOUNTS` employee IDs or from `SOC_TEST_CIDRS` left out (the page says how many). No weighted risk score. Every company is read: there is no cap on how many.
* **Detections** – the correlation rules, their thresholds, and when each last fired and how often in the last 90 days, counted from the same genuine detection events the view lists.
* **Audit integrity** – verifies the hash chain over `security_events` on demand. The verifier streams the table, so memory stays flat at any size; a button press stops after 45 seconds on a very long chain, and the scheduled check (03:45 nightly) verifies all of it.
* **Posture** – live configuration checks with the setting to change. Reports whether a control is on, never a secret.
* **Users & audit** (admin) – accounts (whether each is still listed in `SOC_LOGIN_EMAILS`, disable / enable, unlock) and the append-only record of everything done in the console.

## IP locations

Every IP address the console shows (event lists and drawers, the busiest sources, sessions,
bans, Ban review, the Firewall view, log analysis, the audit trail) carries its approximate
place, such as *London, GB*, with the region, country and owning network on hover. The
Lookup view has the full record. Addresses that can't have a location say what they are
instead: *private network*, *carrier NAT*, *this server*, *link-local* or *reserved range*
(the documentation addresses `scripts/generate_real_events.py` uses are reserved).

* **Where it comes from:** two GeoIP database files on the server, read by
  `utils/ip_geo.py`. No address is sent anywhere; the browser asks the console's own
  `/socperson/api/geo` for every address on screen in one request.
* **Getting the files:** `scripts/update_geoip.sh` downloads DB-IP's free monthly *IP to
  City Lite* and *IP to ASN Lite* (CC BY 4.0; the Lookup view shows the credit the licence
  asks for), checks each one, and only then replaces the old file. On the EC2 host the
  auto-deploy installs `hrzest-geoip.timer`, which runs it a few minutes after it is installed and on
  the 5th of every month (`journalctl -u hrzest-geoip` shows what it did;
  `sudo systemctl start hrzest-geoip` runs it now). Anywhere else, run
  `bash scripts/update_geoip.sh` from the checkout. The app notices a new file within a minute.
* **MaxMind instead:** GeoLite2-City and GeoLite2-ASN (free account) are the same format.
  Point `GEOIP_CITY_DB` / `GEOIP_ASN_DB` at them and keep them updated yourself.
* **How far to trust it:** usually right about the country, often about the city. Mobile,
  VPN, proxy and cloud addresses show where the network is registered, not where the
  person is. The Lookup view warns when the data is over 60 days old.
* **Without the files** the console shows no locations and works as before.

## Real test traffic on a local or dev server

`scripts/generate_real_events.py` fills a local or dev HRZEST with real activity by using it over HTTP. It signs in and browses as an admin, tries made-up accounts from one address (credential stuffing), probes like a scanner (honeypot paths, SQL injection and path traversal in the URL, an attack-tool User-Agent), downloads the salary report six times, reuses a session cookie from another browser and network, and calls the mobile API. The app records all of it exactly as it would for anyone, so Events, Alerts, Detections, Traffic, Ban review and Response → Signed in show what really happened. Nothing is written to the database directly.

```
GEN_ADMIN_USER=admin GEN_ADMIN_PASSWORD=... python scripts/generate_real_events.py http://localhost:5000 [--company acme] [--scenario probes] [--rounds 3]
```

- **Credentials** come from the environment only (`GEN_ADMIN_USER` / `GEN_ADMIN_PASSWORD`, optionally `GEN_EMPLOYEE_ID` / `GEN_EMPLOYEE_PASSWORD`). Scenarios needing a missing one are skipped. The failed sign-ins use made-up accounts, so your own account is never locked out.
- **Source addresses** are documentation addresses (192.0.2.x, 198.51.100.x, 203.0.113.x, never real hosts) sent as `X-Forwarded-For`. Start the server with `TRUSTED_PROXY_HOPS=1` so it uses them; otherwise every request comes from 127.0.0.1, which the console leaves out as the server's own traffic. Don't list those ranges in `SOC_TEST_CIDRS`. The scanner address usually ends up banned or in Ban review.
- **Where it runs:** this machine and private-network addresses only. Any other host needs `--allow-host <that exact host>`, and `hrzest.com` / `www.hrzest.com` (plus `GEN_REFUSE_HOSTS`) are refused whatever is passed.

## How it is protected

* Separate accounts, session keys and guard from every other login; other sessions grant nothing here and a console session grants nothing elsewhere.
* Emailed one-time code for listed addresses only; the code is stored as an HMAC keyed with the app secret, expires in 10 minutes and is cleared by the statement that accepts it; lockout after 5 wrong codes for 15 minutes; listed and unlisted addresses see the same screens; session re-validated against the database and `SOC_LOGIN_EMAILS` on every request.
* The account's own password after the code (Argon2id; a wrong one counts toward the same lockout). The code step can only *set* a password on an account that has none, so a stolen inbox is not enough once one is set; until the first sign-in sets it, whoever completes that sign-in chooses it. That window, and the fact that email is the only other factor, are why the network allow-list is enforced in production.
* Or a passkey instead of the code and password: WebAuthn with user verification required, bound to the console's own address, discoverable (the sign-in options name nobody), the signature counter checked, each challenge single-use for 5 minutes; added only within 10 minutes of a sign-in; every addition, removal and use in the audit trail (`utils/soc_passkeys.py`).
* Unreachable at `/<company>/socperson`; `socperson` (and the old `soc`) are reserved URL segments so no company can claim them. The old `/soc` path answers 404.
* Every response is `no-store` and `noindex`; its JS/CSS are served only to a signed-in session, except the sign-in page's stylesheet and its one optional script, `soc-login.js`, which only shows the passkey button.
* Every query is parameterised and runs read-only with a statement timeout. Event data is rendered as text only (no `innerHTML`, no inline script), enforced by `tests/test_soc_frontend_static.py`.
* Authenticated analysts are exempt from the WAF only on `/socperson/api/` so they can search for attack strings; the login page stays inspected, except the passkey sign-in's WebAuthn body, whose random base64url reads as attack text by chance (`docs/SECURITY_HARDENING.md`, *Passkeys*). Pasted logs are uploaded as a file for the same reason.
* Every login, failure and action goes to `att_master.soc_audit_log` (append-only: triggers refuse UPDATE, DELETE and TRUNCATE) and is mirrored into the normal security stream so it ships off-box with everything else.

## Limits to know about

* Each event records the company its request ran as (`security_events.tenant`, also inside the hash-chained `extra_json`). Events from before that was recorded fall back to the first segment of the request path, which usually does not name the company (the company prefix is taken out of the path before the app sees it), so older company activity is mostly unattributed. Platform pages belong to no company.
* Locations are estimates from a free offline database (see [IP locations](#ip-locations)). There is no threat-intelligence enrichment: reputation, VPN and hosting checks have to be done outside the console (the owning network's name is often a hint).
* The append-only triggers stop the application role from rewriting or emptying the SOC audit trail, not a database owner (who can switch a trigger off); forward it off-box for that (see `SECURITY_HARDENING.md`).
* Cross-tenant views read each tenant in turn (cached 45 s, 300 tenants max, short per-tenant timeout); a tenant that errors is skipped and counted.
* The Logs view was checked against a real Loki 3.4.2 holding lines labelled the way both log pipelines label them (`app="hrms"`, `env`, `level`, `security_event`): searches, `| json` filters, Loki's reason for a malformed query, and the refusal of metric queries. The automated browser test uses a stand-in that answers the same way, since CI has no Loki.
* It complements, and does not replace, a SIEM: it sees what this application emits, not your hosts or network.
