# Security hardening — what was built, how to turn it on, and what it does *not* do

This document accompanies the hardening work done after the security review.
Every control below exists in code with tests; each section says what changed,
the settings that govern it, how to roll it out safely, and — importantly —
its limits. Controls that are only partly effective are called out rather
than rounded up.

> **Upgrade checklist (things that change behaviour on deploy)**
> 1. Set `HONEYPOT_REPORT_SECRET` (long random string) in `.env`.
> 2. Backups now refuse to write plaintext. Set `BACKUP_ENCRYPTION` (+ recipient)
>    or the nightly job will fail until you do. See *Backups*.
> 3. Mobile/API check-in routes now enforce the company's location setting
>    (`MOBILE_REQUIRE_LOCATION`, default on). Employees who deny location
>    permission will be asked to grant it.
> 4. `LIVENESS_MODE` ships as `warn`; flip to `enforce` after the mobile app
>    release is in users' hands. See *Attendance integrity*.
> 5. Outside `APP_ENV=development` the database layer no longer silently falls
>    back to SQLite (`ALLOW_SQLITE_FALLBACK` restores it).

---

## 1. Real client IP, bans and rate limits

**Problem.** Behind rootless Podman's `slirp4netns` every visitor reaches nginx
from one internal gateway address. IP bans, the WAF auto-ban, the honeypot ban
and Flask-Limiter all keyed on that address, so five hostile requests — or one
scanner hit on `/.env` — banned *everyone*. The WAF's `--\s` pattern also
blocked ordinary prose ("Great work -- keep it up") and fed that counter.

**What changed** (`utils/client_ip.py`, `utils/waf.py`, `app.py`, `extensions.py`,
`blueprints/honeypot_routes.py`)

| Control | Behaviour now |
|---|---|
| Never-ban list | Loopback, RFC1918, CGNAT, link-local, ULA, unparseable → never IP-banned. Add office/probe CIDRs with `WAF_NEVER_BAN_CIDRS`. |
| Existing bans | A stale ban row on a protected address is ignored by `_enforce_ip_ban`. |
| Ban scope | Automated bans go to `public.banned_ips` so an attacker can't hop tenant URLs; enforcement checks tenant + public. |
| Ban semantics | One write path (`waf.ban_ip`): never shortens a longer/permanent ban. Honeypot bans expire (`HONEYPOT_BAN_MINUTES`, default 7 d) instead of being permanent. |
| Rate-limit key | Routable IP → the IP. Shared address → IP + signed-session identity (anonymous traffic stays in one bucket; no client-controlled discriminator). |
| Proxy trust | `TRUSTED_PROXY_HOPS` (default 1) replaces the hard-coded ProxyFix. Never set it higher than the real proxy count. |
| WAF patterns | Comment markers only match when they terminate a value or follow SQL syntax; `UN/**/ION`, `/*!…*/` and `;--` are still caught. |
| Visibility | A production request from a non-routable address logs one CRITICAL line; withheld bans log `waf.ban_skipped_shared_ip`. |

A latent bug was fixed on the way: `log_security_event(..., ip=...)` at ERROR
level raised `TypeError`, so **every HTTP honeypot hit returned 500 and never
banned or alerted**.

**Fix the root cause.** The above is a safety net. To get real client IPs:
Podman ≥ 5 with `pasta` (`containers.conf`: `[network] default_rootless_network_cmd="pasta"`),
or host networking for nginx, or a trusted edge that forwards the real address
(then set `TRUSTED_PROXY_HOPS=2`). `scripts/host_hardening.sh` reports which
mode the host is in.

**Limits.** With a collapsed address, IP-keyed *detections* (credential
stuffing by source, recon→probe) cannot fire; account lockout and the
per-account rules still work.

---

## 2. Honeypot isolation

**Problem.** The internet-facing decoy container was given the entire
production `.env` because `utils.alerts` imported the Flask app just for a logger.

**What changed.** `utils/alerts.py` no longer imports `extensions`; the honeypot
service in `compose.yaml` has an explicit environment allow-list (alert
webhook + a dedicated `HONEYPOT_REPORT_SECRET`) and no `env_file`. Hits are
reported to the app over a signed channel (`/webhooks/honeypot`, HMAC over
`timestamp.body`, 5-minute skew, payload = `{ip, port, protocol, bytes}` only —
never attacker bytes). The app records `honeypot.tcp_decoy_hit` and raises the
source in the SOC console's **Ban review** queue with a suggested ban of
`HONEYPOT_TCP_BAN_MINUTES` (default 24 h); an analyst decides, or it is banned
at once with `SOC_AUTO_BAN=true` (see docs/SOC.md).

**Limits.** The honeypot still uses the app *image*, so the code is present
(secrets are not). It runs read-only, `cap_drop: ALL`, no backend network.

---

## 3. Audit-log integrity and database roles

**Problem.** The "immutable" audit log was protected by a trigger that the
application's own role (the Postgres superuser by default) could drop, and by a
session setting (`audit.bypass`) that any connection could flip. Nothing would
have revealed tampering.

**What changed**

1. **Hash chain** (`migrations/audit_integrity.py`). A `BEFORE INSERT` trigger
   stores `prev_hash` and `row_hash = SHA-256(prev_hash ‖ row)` for
   `audit_logs` and `security_events`, serialised by a row lock on
   `audit_chain_head` so concurrent writers cannot fork it. Applied to **every**
   tenant at boot, not just new ones.
2. **Off-box anchors** (`utils/audit_jobs.py`). The head hash of every chain is
   logged each 10 minutes → stdout → Promtail → Loki on another host. An
   attacker who rewrites rows *and* recomputes the chain in the database cannot
   rewrite the copy they can't reach. A Loki rule (`observability/log-server/rules/`)
   alerts if anchors stop (dead-man's switch).
3. **Verification.** Daily in-app (`audit.chain_violation` at CRITICAL), and
   `scripts/verify_audit_chain.py [--anchors file.jsonl]` on demand.
4. **Bypass compiled out.** `audit.bypass` only exists in the trigger function
   when `APP_ENV=development` or `FLASK_ENV=testing`.
5. **Split database roles** (opt-in; `database.py`, `scripts/provision_db_roles.py`).
   `DB_USER` becomes a non-owner DML role; `DB_OWNER_USER` is used only inside
   `owner_privileges()` for migrations, tenant provisioning/deletion and
   verification. The runtime role has no DDL, can only `INSERT`/`SELECT` the
   audit tables, and cannot read the chain head (the chain trigger is
   `SECURITY DEFINER`).
6. **Retention for `security_events`** (`utils/event_retention.py`; off until
   `SECURITY_EVENTS_RETENTION_DAYS` and `SECURITY_EVENTS_ARCHIVE_DIR` are set).
   Nightly at 03:15, one worker, the oldest calendar month that ended before the
   cut-off goes in four steps:
   - its rows are walked in chain order from the chain's start, and each one must
     still hash to its stored `row_hash`. A row that doesn't stops the run, and
     nothing is deleted.
   - they are written to `security_events-<YYYY-MM>-<ids>.jsonl.gz` with a
     `.manifest.json` (counts, ids, the chain hash before and after, the file's
     SHA-256).
   - the file is read back and checked.
   - in one owner-role transaction, the append-only trigger is switched off for
     that transaction only, exactly those rows are deleted, and
     `audit_chain_head.start_hash` is set to the last archived row's hash.

   The verifier then walks from that start instead of the genesis value. Old
   off-box anchors that now point into an archive count as present with
   `scripts/verify_audit_chain.py --anchors … --archive-dir <dir>`.
   - **Floor.** Nothing younger than 180 days is ever deleted (the CERT-In
     directions' log-retention period for India), whatever the setting.
   - **No new capability.** The trigger is unchanged, and deleting still needs
     the table owner. Under the role split the runtime role can't do it.
   - **Storage.** Keep the archive folder on a disk that is backed up, and
     ideally copied off the server (in India). The app writes it and never
     deletes it.
   - **By hand.** `scripts/security_events_archive.py status | run [--all] | verify`.
   - **In the console.** Retention appears under Posture, and each run is a
     security event (`audit.retention_archived` / `audit.retention_failed`).

**Roll-out.**
```bash
PG_ADMIN_USER=postgres PG_ADMIN_PASS=… DB_NAME=… DB_HOST=… \
HRZEST_OWNER_ROLE=hrzest_owner HRZEST_OWNER_PASS=… \
HRZEST_APP_ROLE=hrzest_app     HRZEST_APP_PASS=… \
  python scripts/provision_db_roles.py --dry-run     # read it, then run without --dry-run
# .env: DB_USER=hrzest_app DB_PASS=…  DB_OWNER_USER=hrzest_owner DB_OWNER_PASS=…
```
Verified: the tenancy, platform-admin, onboarding, auth, audit and WAF suites
(442 tests) pass when run as the restricted, non-superuser role against
Postgres 16 (this exercised tenant provisioning, tenant `DROP SCHEMA` and audit
writes under the split). `tests/test_db_role_split.py` asserts the privilege
boundary directly but has **not yet been run in that mode** -- run it
(`DB_USER=<runtime> DB_OWNER_USER=<owner> pytest tests/test_db_role_split.py`)
before relying on the split.

**Honest limits.**
* The web process still holds the owner credential (migrations and signup-time
  tenant provisioning run in-process). The split defeats **SQL injection and a
  stolen runtime password**; it does not defeat full compromise of the app
  process. Moving provisioning/migrations to a separate privileged worker is the
  next step and is not done here.
* A database superuser can still disable triggers — which is what the
  off-box anchors are for.
* Rows written before the chain existed are reported as `unchained_legacy_rows`;
  they cannot be retroactively proven.
* **Row-level security was not added.** Tenant isolation is schema-per-tenant;
  RLS on the few shared tables would need `SET app.company_id` threaded through
  every request path and cannot be validated safely without the full suite as a
  safety net. It remains a recommendation.

---

## 4. Attendance integrity

**Problem.** A face check-in compared any uploaded JPEG's encoding to the
registered one: a photo of the employee passed, a captured request could be
resent, GPS was client-supplied, a client could skip the geofence by omitting
coordinates, and no evidence of a punch was kept. The landing page advertised
"Liveness Detection: Active".

**What changed** (`utils/liveness.py`, `utils/punch_integrity.py`, hooks in
`blueprints/attendance.py` and `blueprints/employee_portal/checkin.py`, web + mobile clients)

| Layer | Detail |
|---|---|
| Challenge | `POST /api/attendance/challenge` issues a single-use, employee-bound, 2-minute nonce and a **server-chosen** action (blink / turn head / smile). Nonce stored hashed. |
| Liveness | The client submits ~12 small frames; the server measures eye-aspect-ratio, nose-vs-eye-line parallax and mouth width across them, requires the *requested* action, rejects multi-face frames, and requires the frames to match the registered face. |
| Replay | Exact SHA-256 of the submitted photo checked against 90 days of evidence (blocked); 256-bit difference hash near-duplicates are flagged. |
| Environment | Android `mocked` flag refused (`MOCK_LOCATION_POLICY`); optional per-company office public-IP allow-list (flag-only if the IP is unverifiable). |
| Missing location | `/api/employee/checkin`, `/api/attendance/checkin` and offline sync no longer skip the geofence when coordinates are omitted. A rejected online punch is no longer parked in the offline queue. |
| Evidence | One append-only `punch_evidence` row per attempt (channel, device id, IP, coordinates, liveness verdict, photo fingerprints, flags, outcome). HR review queue: `GET /api/admin/attendance/flagged`. |

Settings: `LIVENESS_MODE=off|warn|enforce` (default `warn`),
`PHOTO_REPLAY_MODE=off|flag|block` (default `block`),
`MOCK_LOCATION_POLICY=flag|block` (default `block`),
`MOBILE_REQUIRE_LOCATION` (default `true`). Office networks:
`POST /api/admin/attendance/office_networks {"cidrs":[…],"require":true}`.

**Roll-out.** Ship with `warn`; watch `attendance.liveness_*` events and the
flagged queue; release the updated mobile app; then set `LIVENESS_MODE=enforce`.
Thresholds (`utils/liveness.py`) are conservative defaults chosen from published
ranges — tune them against real kiosk captures before enforcing.

**What this does *not* stop** — say so to anyone who relies on it:
* A **pre-recorded video** of the real employee performing the *requested*
  action, replayed to the camera. Randomising the action raises the cost; it is
  not presentation-attack-detection hardware.
* A **real-time deepfake**, or a client that hooks the camera/location APIs.
  `mocked` and `device_id` are client-reported and are trivially omitted by a
  modified client.
* **Device attestation (Play Integrity / App Attest) was not built.** It needs
  Google/Apple credentials and server-side verification that I can't validate in
  this environment; shipping unverifiable crypto would be worse than naming the
  gap. It is the correct next control for the mobile channel.
* The landing-page "99.9%" figure is not backed by any measurement; remove or
  substantiate it.

---

## 5. Personal-data lifecycle and key management

**What changed** (`utils/privacy.py`, `blueprints/privacy.py`, `migrations/column_migrations.py`)

* **Retention.** Daily job purges check-in face photos (`FACE_LOG_RETENTION_DAYS`,
  30), punch evidence (`PUNCH_EVIDENCE_RETENTION_DAYS`, 180) and spent challenges.
* **Subject access.** `GET /api/employee/privacy/export` (own data, decrypted,
  secrets omitted) and `GET /api/admin/privacy/employee/<id>/export` (audited).
* **Erasure.** `POST /api/admin/privacy/employee/<id>/erase {"confirm":"<id>"}`
  (admin role only, refuses administrator accounts): deletes biometric files,
  documents, tokens, push tokens, evidence; anonymises the employee row and
  disables login; keeps attendance/payroll rows required for statutory
  retention. Returns a manifest. Employees can *request* erasure
  (`/api/employee/privacy/erasure_request`).
* **Consent ledger.** Append-only `consent_records`
  (`/api/employee/consent`). Enforcement `BIOMETRIC_CONSENT_REQUIRED` is **off**
  by default because no consent screen exists in the clients yet — build the
  screen, then enable it.
* **Encryption at rest: AES-256-GCM** (`utils/pii_crypto.py`). PII columns
  (`encrypt_pii`) and every private upload (`utils/storage.py`
  `save_private`/`open_private`) are encrypted with AES-256-GCM, using a key
  derived from `ENCRYPTION_KEY` via HKDF-SHA-512. No new secret is needed.
  Legacy Fernet (AES-128-CBC) values and plaintext files still read correctly.
  **After deploying, run once:** `scripts/rotate_encryption_key.py` (upgrades
  Fernet column values to AES-256-GCM) and `scripts/encrypt_private_uploads.py`
  (encrypts existing files in place). Use `--dry-run` first for both.
* **Biometric images** (face photos, kiosk face logs, admin photos under
  `dataset/`) are AES-256-GCM on disk too. Every read and write goes through
  `utils/storage.py` (`save_image`, `save_upload`, `open_image`,
  `decrypted_stream`, `send_image`). Never `open()`, `Image.open()`,
  `load_image_file()` or `send_file()` these paths directly. **After
  deploying, run once:**
  `python scripts/encrypt_private_uploads.py --root dataset` (dry-run first).
  Run it only after this release is live: older code can't read encrypted photos.
* **Employee email and phone** are encrypted the same way, with an
  HMAC-SHA-512 blind index beside each (`email_bidx`, `phone_bidx`) for
  exact-match lookups (admin search, email blast). Partial search on them
  no longer works. Existing rows are encrypted by the
  `employee_contact_encryption_v1` migration on startup. Write with
  `encrypt_contact()`; look up with `contact_lookup_keys()`.
* **Decrypt on fetch** (`database.py`): any text value starting `hz2:` is
  decrypted as psycopg2 reads it, so application code always sees plaintext.
  Consequence: **code that reads an encrypted column and writes it back
  must re-encrypt** (`encrypt_pii(decrypt_pii(v))`), or it stores plaintext.
  Use `raw_text(cursor)` when you need the stored ciphertext.
* **Passwords: Argon2id** (`utils/auth.py`, 19 MiB / t=2 / p=1, the OWASP
  baseline). bcrypt and pbkdf2 hashes still verify and are rehashed to Argon2id
  on the user's next successful login (`password_needs_rehash`).
* **TLS** (`nginx/nginx.conf.template`): TLS 1.2+ with 256-bit AEAD suites
  only (ECDHE + AES-256-GCM-SHA384 / ChaCha20-Poly1305). TLS 1.3 is pinned
  to `TLS_AES_256_GCM_SHA384:TLS_CHACHA20_POLY1305_SHA256`, with X25519/P-384
  key exchange.
* **Key rotation.** `ENCRYPTION_KEY` encrypts; `ENCRYPTION_KEY_PREVIOUS`
  (comma-separated) only decrypts. `scripts/rotate_encryption_key.py` finds
  every encrypted value (AES-256-GCM `hz2:` or legacy Fernet) in every text
  column and re-encrypts it under the current key (dry-run first). Run
  `scripts/encrypt_private_uploads.py` as well to re-key uploaded files.
* **Backups** (`scripts/backup_db.sh`, `scripts/restore_test.sh`). Encrypted to a
  *public* key (`BACKUP_ENCRYPTION=gpg|age`) so the host can write but not read
  history; SHA-256 sidecar; offsite copy (`BACKUP_REMOTE=s3://…|rclone:…`);
  refuses plaintext unless `BACKUP_ALLOW_PLAINTEXT=1`. `restore_test.sh`
  decrypts on a trusted machine, restores into a scratch DB, recomputes the audit
  chain. Run it on a schedule — an untested backup is a hope.

**Limits.** Retention windows and the "kept" list are policy decisions; have
counsel confirm them for your jurisdictions (DPDP Act 2023, GDPR Art. 9). The
erasure routine blanks known free-text columns (`reason`, `subject`,
`description`, `message`) but cannot know about free text added later. Backups
taken before this change are plaintext.

---

## 6. Detection engineering

`utils/detections.py` correlates what the platform already records; it runs
every `DETECTIONS_INTERVAL_MINUTES` (5). ERROR-level rules page through the
existing webhook/email alerting; all persist to `security_events` (SOC
dashboard). Duplicate suppression is a per-(rule, key) cooldown claimed with an
atomic upsert, so every gunicorn worker can schedule it. An ERROR-level rule also
opens a case in the SOC console (one open case per rule).

| Rule | Fires when |
|---|---|
| `credential_stuffing` | one IP fails against ≥5 accounts / ≥8 attempts in 10 min |
| `distributed_bruteforce` | one account fails from ≥5 IPs in 10 min |
| `tenant_boundary_probe` | ≥3 cross-tenant session mismatches in 15 min |
| `privilege_probe` | ≥5 role-denied (ERROR) requests by one identity in 15 min |
| `recon_then_probe` | an address touched a honeypot **and then** hit WAF/auth failures |
| `waf_burst_distributed` | ≥50 WAF blocks from ≥5 IPs in 5 min |
| `pii_reveal_burst` | ≥20 masked-data reveals by one user in 10 min |
| `mass_export` | ≥5 export/download actions by one actor in 10 min |
| `sensitive_admin_change` | role / bank / payout / erase / payroll-unlock / recovery-email audit actions |
| `mass_delete` | ≥`DETECT_MASS_DELETE_COUNT` (5) deletes (`delete_*` audit actions, `privacy.erase`) by one actor in 10 min |
| `admin_new_country` | an admin (the admin sign-in: admins, HR, managers) signs in from a country the account never signed in from (`auth.new_login_ip`; needs the GeoIP files) |
| `account_takeover_pattern` (ERROR) | a sign-in from an address the account never used, then within 60 min, from that address and company, **that same account's** password, MFA or recovery email changed (matched on the keyed `account_key`, so an admin resetting someone else's password is not a hit) |
| `password_guessed` (ERROR) | a password accepted (`auth.password_accepted`, logged wherever a password checks out, before the emailed code) after ≥`DETECT_PASSWORD_GUESSED_FAILURES` (8) wrong ones for that account and company in the 2 h before |
| `stuffing_success` (ERROR) | a password accepted from an address that failed against ≥`DETECT_STUFFING_SUCCESS_ACCOUNTS` (5) **other** accounts in the hour before |
| `payroll_diversion_risk` (ERROR) | an employee's bank details changed (`update_bank_details`) within `DETECT_BANK_CHANGE_DAYS` (7) days before a salary disbursement run that pays them, or while the run waits for approval |
| `impossible_travel` | one employee's accepted punches ≥200 km apart within 60 min |
| `shared_device` | one device id punched for ≥3 employees in 24 h |
| `repeat_mock_location` / `repeat_liveness_failure` / `photo_replay` | repeated spoofing signals per employee |
| `payroll_off_hours` | pay, payslip or bank data viewed, exported or changed outside the company's working hours (its time zone, shift start/end ± `DETECT_OFF_HOURS_GRACE_MINUTES` (120), working days, holidays) |
| `session_browser_switch` | a signed-in session is used from a different browser family (`utils/session_context.py`) |
| `session_network_hopping` | one account's session moves across ≥`DETECT_SESSION_NETWORKS` (4) networks (IPv4 /24, IPv6 /48) in 30 min |
| `http_error_spike` | one status (401, 403, 404, 429, or any 5xx) answered ≥100 times in 10 min **and** ≥5× its average 10 minutes over the day before (request telemetry, `utils/http_telemetry.py`) |
| `watchlist_hit` (WARNING, or ERROR per entry) | any activity of an address, range (CIDR, at most /16 or IPv6 /32) or account an analyst put on the console's Watchlist: any security event except detections and the console's own, and firewall blocks of a watched address (`utils/soc_watchlist.py`). One alert per entry per `DETECT_WATCHLIST_ALERT_MINUTES` (30), counting everything since the previous one. Entries need a reason and expire after 1, 7, 30 or 90 days; adding, changing and removing them is in the SOC audit log |

**When a rule cannot run.** Each rule runs on its own, with at most
`DETECT_RULE_TIMEOUT_SECONDS` (30) per query: a rule that fails or times out is
recorded and the others still run (before, one broken rule silently skipped
every rule after it for that company). Every run is stored in
`att_master.detection_runs` (14 days). The console's Detections view shows the
engine's state and each failing rule with its error, the header shows a tag
when the engine is failing or has not run for three intervals, and failing
rules raise one `soc.detection_rule_failed` ERROR alert per 6 hours.

**Suppressions.** An analyst can silence one rule for one address, range, account, or the exact finding an alert came from (its `detection_key`), for 1, 7 or 30 days, with a reason: from a detection's event drawer (Silence) or the Suppressions card on Detections (`utils/soc_suppressions.py`, `att_master.soc_suppressions`). The rule still fires for everything else and every other rule still fires for the same target. The engine counts each alert a suppression held back, with its latest description. If suppressions cannot be read, none applies. Adding and removing one is in the SOC audit log. Watchlist alerts cannot be suppressed: change or remove the watch instead.

**Response times.** The console's Response times view (Assess) shows, per severity, how long alerts take to be acknowledged and closed and cases to be answered and resolved (median and 90th percentile), the share on time against targets, who acknowledges, and everything overdue now (`utils/soc_response.py`). Alerts fall in three classes: critical (CRITICAL events and detections at ERROR), high (other ERROR events) and medium (WARNING detections); cases use their own severity. Targets default to acknowledge in 15 min / 1 h / 4 h / 1 day (critical / high / medium / low) and resolve in 4 h / 24 h / 72 h / 7 days, set with `SOC_SLA_ACK_MINUTES` and `SOC_SLA_RESOLVE_HOURS` (`critical=15,high=60`). The header shows "N overdue" while a critical alert waits unacknowledged past its target, or a critical or high case has no response. Closing an alert counts as acknowledging it; a case is answered by the first change or note a person makes.

**CERT-In reporting.** The CERT-In Directions of 28 April 2022 (section 70B(6) of the IT Act) require the incidents listed in their Annexure I to be reported to CERT-In within 6 hours of noticing them (incident@cert-in.org.in, phone 1800-11-4949, fax 1800-11-6969). CERT-In's FAQ (Q30) allows sending what is known within that time and the rest later. An analyst marks a case reportable from its drawer, choosing the Annexure I type and when the incident was noticed (`utils/soc_certin.py`, the `certin_*` columns of `att_master.soc_cases`). The drawer then counts down to the deadline, and the header shows "CERT-In due in …" or "CERT-In report overdue" until the report is recorded. Cases has a CERT-In filter, reports still owed first. Recording the report stores when, how (email, phone, fax or another way), any CERT-In reference, and who recorded it, with whether it was within the 6 hours. Copy report details / Download .txt gives the case's details for CERT-In's incident reporting form, with times in IST and UTC, the evidence with accounts masked, and the case timeline. The organisation's point of contact (Annexure II) and the affected systems are left for the analyst to add. A case can be flagged as involving personal data. The console then notes that the DPDP Act, 2023 may also require telling the Data Protection Board and the people affected, and says plainly that it has not verified that timing and does not count down to it. Marking, changing, taking back (only before it is reported) and recording the report go in the SOC audit log and the case timeline; each export goes in the audit log.

**Passkeys.** A SOC user can sign in with a passkey instead of the emailed code and password (`utils/soc_passkeys.py`, `att_master.soc_passkeys`). A passkey is a WebAuthn credential the browser offers only on the console's own address, so a look-alike page cannot collect it, and every use needs the device's screen lock or biometrics: user verification is required both in the request and in the server's check. A person adds one from the console (Passkeys, under their name). This works only within 10 minutes of signing in, so a session left open cannot quietly enrol another device. Each person can have at most 10. Signing in with a passkey still needs an active account listed in `SOC_LOGIN_EMAILS`, not locked, from an allowed network. A passkey that fails verification counts toward the same lockout. The signature counter catches a cloned authenticator, and each challenge is used once and expires after 5 minutes. The challenge for adding a passkey is kept in `att_master.soc_passkey_challenges`, for the account and the session that asked. It is not in the session cookie, which the console's overlapping requests write back as they finish. The sign-in options name no account (discoverable credentials), so they say nothing about who has a passkey. People remove their own; an admin can remove all of a person's passkeys from Users & audit (a lost or stolen device). Adding, removing and each passkey sign-in (`login` with detail `passkey:<id>`) are in the SOC audit log. The relying party is the console's host, the pinned `ALLOWED_ORIGINS` host as for the app's other WebAuthn use, and only the request's own origin is accepted. The sign-in page's only script, `soc-login.js`, is optional: it shows the passkey button where the browser supports it. The passkey sign-in request is left out of the app's signature WAF (`_WAF_EXEMPT_PATHS`, headers still inspected) and, like the app's other WebAuthn routes, out of CRS rule 942440: its random base64url text can read as `0x` plus hex or as a `--` comment, and a 403 there would count toward banning the analyst's address. py_webauthn parses every field of it strictly and checks the signature. Passkeys left from the console's old second sign-in step (removed in November) have no name. The migration retires them rather than letting them become a full sign-in.

Every threshold is an env var (`DETECT_*`). Loki rules for the dead-man's switch,
detections, honeypot hits and "non-routable client IP" are in
`observability/log-server/rules/hrzest-security.yaml`.

**Limits.** These are thresholds on telemetry, not a SIEM: they need tuning
against your baseline, and `security_events` is a single platform-level table
(written by a background thread with no tenant context).

---

## 7. Supply chain and deployment

* **Actions pinned by commit SHA** in all workflows (Dependabot keeps them
  current); least-privilege `permissions:`; the archived `semgrep-action` replaced
  by the CLI; `snyk/actions@master` pinned.
* **Build once, sign, deploy by digest** (`deploy.yml`): CI builds the image,
  pushes to GHCR, signs it keylessly (cosign/Sigstore), attaches a CycloneDX
  SBOM, and the host runs `scripts/deploy_verified_image.sh`, which refuses
  tag-addressed or unsigned images. The host no longer builds.
* **DAST.** `.github/workflows/dast.yml` — weekly ZAP *baseline* (passive: no attack
  payloads) against `STAGING_URL`, a repository variable set to https://hrzest.com
  until a separate staging site exists. Fails if the variable is missing. Findings go
  to the run's `zap_scan` artifact, not a public issue. Never switch it to the active
  full scan while it points at production.
* **Infrastructure that existed only in comments** is now code:
  `scripts/host_hardening.sh` (ufw + NAT redirects + podman auto-update/restart +
  rootless-network check); `deploy.sh` rewritten to match the real Podman stack.
  The `terraform/` directory cited by older comments is **not in this
  repository**; those comments were corrected, not the infrastructure invented.
* **Database fail-closed.** No silent SQLite fallback outside development.

**Limits / not done.** Base images are tag-pinned, not digest-pinned (nothing
bumps digests automatically for a `Containerfile`; Trivy scans every build
instead). The deploy path and `host_hardening.sh` could not be exercised
end-to-end from this environment — run them on a staging host first
(`--dry-run` is supported). The three overlapping CI workflows were pinned and
aligned, not merged, to avoid breaking required-status-check names.

---

## 8. Mobile and desktop agent

* The app now sends a per-install `device_id` and the `mocked` flag, and no
  longer queues a punch the server explicitly refused.
* **Not built:** certificate pinning and root/jailbreak detection need native
  modules and a rebuild/EAS cycle that can't be validated here; the web-build
  token fallback to `AsyncStorage` is unchanged (native builds use SecureStore).
* The Wi-Fi posture agent's score is client-asserted (relayed by the user's own
  browser). Treat `device.wifi_risk_reported` as telemetry, not a control; it can
  only ever terminate the reporter's own session.

---

## Verification performed (and what was not)

Executed here, against PostgreSQL 16, all passing:

| Suite | Result |
|---|---|
| `test_waf`, `test_client_ip_trust`, `test_redis_cache`, `test_rate_limit_defense`, `test_honeypot` | passed |
| `test_honeypot_isolation`, `test_audit_integrity`, `test_punch_integrity`, `test_route_auth_guards` | 112 passed |
| `test_detections`, `test_privacy`, `test_encryption_rotation`, `test_database_failclosed` | 57 passed |
| `test_liveness` | passed |
| 442-test subset (org, platform admin, auth, security events, helpers, onboarding, WAF, IP trust, honeypot) **as the restricted DB role** | passed |

Also: `flake8 .` clean; `bandit -ll -iii` (the CI gate) reports 0 issues; shell scripts
`bash -n` + behavioural checks with a stubbed `pg_dump` (plaintext refused, empty dump
aborts, opt-in works) and `host_hardening.sh --dry-run`; workflows YAML-parsed; changed
mobile/web JS syntax-checked (Babel/Node); `wsgi` imported and each new scheduled job run
once against the test database.

**Not done -- please treat as open:**

* **The complete pre-existing test suite has not been re-run end to end after these
  changes.** Only the suites above were. Areas most likely to need test updates are
  anything that posts to `/api/employee/checkin`, `/api/attendance/checkin` or
  `/api/employee/sync_punches` *without coordinates* (now rejected when the company
  location setting is on; `MOBILE_REQUIRE_LOCATION=false` restores the old behaviour),
  and tests that patch `blueprints.platform_admin.get_master_db` for tenant deletion.
  Run `pytest tests/` before merging.
* The mobile app was not built or run (no device/EAS); its Jest suite was not run
  (dependencies not installed here).
* A real camera against the liveness thresholds; the signed-deploy path and
  `host_hardening.sh` on a real host; the Loki rules in a running Loki.
* `tests/test_db_role_split.py` in split mode (see section 3).
