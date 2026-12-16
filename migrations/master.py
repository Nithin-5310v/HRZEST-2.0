from database import get_db_connection, get_master_db, owner_privileges, grant_runtime_privileges
from extensions import app_log

from .core_tables import _UPDATED_AT_TRIGGER_FN, _attach_updated_at_trigger


def init_master_db():
    """Entry point: runs the registry setup on the owner role (when a
    DB_OWNER_USER split is configured -- see database.owner_privileges) and
    then grants the runtime role DML on att_master."""
    with owner_privileges():
        _init_master_db_impl()
        try:
            db = get_master_db()
            cur = db.cursor()
            grant_runtime_privileges(cur)
            cur.close()
            db.close()
        except Exception as _e:
            app_log.warning("init_master_db: granting runtime privileges failed: %s", _e)


def _init_master_db_impl():
    """Create the att_master tenant-registry schema and its tenants table if
    they don't exist. Postgres has no mid-connection database switch, so this
    is a schema within the shared database now, not a separate physical
    database the way MySQL's att_master was."""
    try:
        # Schema must exist before get_master_db() can SET search_path to it,
        # so this first connection stays on the default (public) schema --
        # get_db_connection() now always resets search_path explicitly on
        # every borrow, so it's safe to use here without leaking att_master
        # onto whichever connection the pool hands out next.
        db = get_db_connection()
        cur = db.cursor()
        cur.execute('CREATE SCHEMA IF NOT EXISTS att_master')
        db.commit()
        cur.close()
        db.close()

        from database import get_master_db
        db = get_master_db()
        cur = db.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tenants (
                id SERIAL PRIMARY KEY,
                company_name VARCHAR(200) NOT NULL,
                subdomain VARCHAR(100) UNIQUE NOT NULL,
                db_name VARCHAR(100) UNIQUE NOT NULL,
                admin_email VARCHAR(200) DEFAULT NULL,
                plan VARCHAR(50) DEFAULT 'starter',
                payment_option VARCHAR(20) DEFAULT 'online',
                status VARCHAR(20) DEFAULT 'active',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Pre-existing masters created before payment_option existed --
        # CREATE TABLE IF NOT EXISTS above is a no-op against them.
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS payment_option VARCHAR(20) DEFAULT 'online'")
        # Payment-dunning state, separate from `status` (which stays purely
        # admin-initiated active/suspended). 'current' = paid up; 'grace' =
        # unpaid past the due date but still inside the 5-day deadline
        # (fully functional, just warned); 'locked' = grace period expired
        # with no payment -- login still works (_resolve_tenant() below
        # doesn't gate on this) but utils/auth.py's billing lock keeps
        # admins on the pay page (employees carry on) until a payment clears it automatically
        # (blueprints/billing_dunning.py's Razorpay webhook), no admin
        # action required either way.
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS billing_state VARCHAR(20) NOT NULL DEFAULT 'current'")
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS grace_period_ends_at TIMESTAMP DEFAULT NULL")
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS locked_at TIMESTAMP DEFAULT NULL")
        # Trial lifecycle (blueprints/trial_billing.py, TRIAL_DURATION_DAYS).
        # subscription_status defaults to 'active' so every pre-existing
        # tenant is unaffected -- only a tenant provisioned through the
        # trial signup path (blueprints/org.py's create_org_setup_trial_confirm())
        # is ever set to 'trialing'. trial_start_date/trial_end_date stay
        # NULL until the tenant's FIRST admin login (app.py's
        # inject_billing_lock_status() stamps them then, not at
        # provisioning) -- the trial clock starts when the company actually
        # starts using the product, not when the mandate was authorized.
        # billing_cycle_day records the day-of-month the mandate was
        # authorized on, for display only (Razorpay's own subscription
        # schedule is the actual source of truth for when a charge fires).
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS trial_start_date TIMESTAMP DEFAULT NULL")
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS trial_end_date TIMESTAMP DEFAULT NULL")
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS subscription_status VARCHAR(20) NOT NULL DEFAULT 'active'")
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS billing_cycle_day SMALLINT DEFAULT NULL")
        # Dedup guard for blueprints/trial_billing.py's check_trial_ending_soon()
        # -- a one-time reminder sent TRIAL_REMINDER_WINDOW_HOURS before
        # trial_end_date; this column is what stops it firing twice.
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS trial_reminder_sent_at TIMESTAMP DEFAULT NULL")
        # Dedup guards: utils/billing_notices.py's renewal reminder (the
        # renewal date last reminded about) and trial_billing.py's daily
        # reminder while an ended trial's grace period runs (the day sent).
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS renewal_reminder_for DATE DEFAULT NULL")
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS grace_reminder_sent_on DATE DEFAULT NULL")
        # The day the company's plan started; its bill renews on that day
        # every month (utils/billing_cycle.py). NULL = renews on the 1st.
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS billing_anchor_date DATE DEFAULT NULL")
        # Business-registration identifier collected at signup (blueprints/
        # org.py's create_org()/api_create_org()) -- lets check_duplicate_gst()
        # block a second free trial/signup under a different company name
        # but the same real-world business, a gap the old company-name-only
        # dedup didn't cover. NULL for tenants provisioned before this
        # existed, or via the former Platform Admin direct-create form (which
        # didn't collect one; free registrations now use the same wizard).
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS gst_number VARCHAR(20) DEFAULT NULL")
        # PAN/CIN, same duplicate-detection purpose as gst_number just
        # above -- backfilled from utils/document_verification.py's OCR
        # extraction once an application is automatically (or manually)
        # approved, used by check_duplicate_pan()/check_duplicate_cin() to
        # catch a re-registration under a different company name/GST that
        # still shares the same real-world business's PAN or CIN. NULL for
        # every tenant provisioned before this existed.
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS pan VARCHAR(20) DEFAULT NULL")
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS cin VARCHAR(30) DEFAULT NULL")
        # OAuth self-serve signup (blueprints/oauth_signup.py) -- the email
        # domain of the Google/Microsoft-verified admin who created this
        # tenant. Written by provision_tenant() whenever a caller passes
        # email_domain (every caller may; only the OAuth signup path relies
        # on it being here, since app-schema company_settings.email_domain
        # already held a per-tenant copy but wasn't queryable across
        # tenants, which "one trial per company domain" needs). The
        # partial unique index below is the actual enforcement (a
        # pre-check in oauth_signup.py just makes the common case return a
        # friendly message instead of a raw constraint-violation error);
        # it deliberately excludes utils/oauth_client.PERSONAL_EMAIL_DOMAINS
        # -- a domain-uniqueness rule would let only the first Gmail user
        # on Earth ever get a trial otherwise. Personal-domain signups are
        # still deduped per full email address via the existing
        # check_duplicate_admin_email().
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS email_domain VARCHAR(255) DEFAULT NULL")
        from utils.oauth_client import PERSONAL_EMAIL_DOMAINS
        _personal_domains_sql = ",".join("'" + d.replace("'", "''") + "'" for d in sorted(PERSONAL_EMAIL_DOMAINS))
        cur.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_tenants_email_domain_unique ON tenants (email_domain) "
            f"WHERE email_domain IS NOT NULL AND email_domain NOT IN ({_personal_domains_sql})"
        )
        # Tables the deploy-time migrations could not create in this
        # tenant's schema (comma-separated; NULL = complete). Such a tenant
        # would read the shared public table instead, so the router answers
        # 503 for it and background jobs skip it (QA SEC-07; written by
        # migrations/orchestration.py).
        cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS schema_missing_tables TEXT DEFAULT NULL")
        # Server-side CSRF-state + PKCE-verifier store for
        # utils/oauth_client.py's Google/Microsoft sign-up-and-sign-in
        # flow. Not the Flask session: SESSION_COOKIE_SAMESITE="Strict"
        # (extensions.py) means the session cookie is NOT sent on the
        # top-level cross-site GET that brings the browser back from the
        # provider's consent screen, so a session-held state would fail
        # verification on effectively every real attempt. Rows are
        # single-use (DELETE ... RETURNING on consume) and opportunistically
        # swept of anything older than 15 minutes on every insert -- no
        # separate scheduled job needed for a table this small/self-limiting.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS oauth_signup_states (
                state VARCHAR(64) PRIMARY KEY,
                provider VARCHAR(20) NOT NULL,
                mode VARCHAR(10) NOT NULL,
                code_verifier VARCHAR(128) NOT NULL,
                tenant_db VARCHAR(100) DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # A Google/Microsoft sign-up waiting for its emailed code
        # (blueprints/oauth_signup.py): the company is only provisioned once
        # the code is entered, like the manual form's tenant_applications.
        # Located by id + a random token carried in the verify link and
        # form -- not the session, for the SameSite=Strict reason above.
        # Deleted when verified; rows older than a day are swept on insert.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS oauth_signup_pending (
                id SERIAL PRIMARY KEY,
                provider VARCHAR(20) NOT NULL,
                subject VARCHAR(255) NOT NULL,
                email VARCHAR(255) NOT NULL,
                name VARCHAR(255) DEFAULT NULL,
                access_token_hash VARCHAR(64) NOT NULL,
                otp_code_hash VARCHAR(64) NOT NULL,
                otp_expires_at TIMESTAMP NOT NULL,
                otp_attempts INT NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Platform-operator identity (blueprints/platform_admin.py) --
        # lives in att_master, not any tenant schema, since tenant
        # admin_users rows only exist inside their own schema and this
        # identity must not be tied to one. Sign-in is the password, then an
        # emailed one-time code, then -- for an operator who has added one --
        # an authenticator-app code (the totp_* columns below, read through
        # utils/platform_totp.py: utils/totp.py's helpers would read the
        # wrong schema's admin_users, since /super_admin/* deliberately has
        # no resolved g.tenant_db).
        cur.execute("""
            CREATE TABLE IF NOT EXISTS platform_admins (
                id SERIAL PRIMARY KEY,
                username VARCHAR(100) UNIQUE NOT NULL,
                password VARCHAR(255) NOT NULL,
                email VARCHAR(200) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Moved by scripts/seed_platform_admin.py --reset. Each console
        # session remembers the value it signed in under, and
        # _platform_admin_required ends it once this moves, so a reset
        # also signs out whoever held the old password. NULL until the
        # first reset, which matches sessions made before this column.
        cur.execute("ALTER TABLE platform_admins ADD COLUMN IF NOT EXISTS password_changed_at TIMESTAMP DEFAULT NULL")
        # The operator's authenticator app (security review 2026-12-15):
        # the secret, encrypted like admin_users.totp_secret and saved only
        # once a code from it is confirmed; the last 30-second step accepted
        # (each code works once); and when it was added, which is part of a
        # console session's version like password_changed_at above, so
        # adding or removing one signs out the operator's other sessions.
        # All NULL until the operator adds one; seed_platform_admin.py
        # --reset clears them.
        cur.execute("ALTER TABLE platform_admins ADD COLUMN IF NOT EXISTS totp_secret TEXT DEFAULT NULL")
        cur.execute("ALTER TABLE platform_admins ADD COLUMN IF NOT EXISTS totp_last_step BIGINT DEFAULT NULL")
        cur.execute("ALTER TABLE platform_admins ADD COLUMN IF NOT EXISTS totp_enabled_at TIMESTAMP DEFAULT NULL")
        # Internal messaging between the platform operator and a company's
        # own admin/HR staff (blueprints/platform_admin.py's per-tenant chat
        # panel, and admin_base.html's company-side widget). Lives here, not
        # in a tenant schema, because platform admin -- which has no
        # g.tenant_db (see this blueprint's module docstring) -- must be able
        # to read/write it directly; tenant_schema is the join key back to a
        # specific company. One shared thread per tenant: sender_kind
        # distinguishes who actually wrote each line, but company_admin and
        # hr both read/write the same thread for their company, since both
        # represent "this company" to the platform operator on the other end.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS chat_messages (
                id SERIAL PRIMARY KEY,
                tenant_schema VARCHAR(100) NOT NULL,
                sender_kind VARCHAR(20) NOT NULL,
                sender_name VARCHAR(150) NOT NULL,
                message VARCHAR(2000) NOT NULL,
                read_by_platform SMALLINT NOT NULL DEFAULT 0,
                read_by_company SMALLINT NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_chat_messages_tenant ON chat_messages (tenant_schema, created_at)")
        # Razorpay orders for the paid public /create_org signup flow (see
        # blueprints/billing.py, utils/razorpay_utils.py). Lives here, not
        # in a tenant schema, because the order is created and paid BEFORE
        # the tenant schema exists -- provisioning only happens once
        # verify_payment confirms the signature. No password/credential
        # field: the provisioned admin account gets a random password
        # (never stored/emailed) and the customer sets their own via the
        # same reset-token link blueprints/auth.py's admin_forgot_password
        # already uses.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS payment_orders (
                id SERIAL PRIMARY KEY,
                razorpay_order_id VARCHAR(100) UNIQUE NOT NULL,
                razorpay_payment_id VARCHAR(100) DEFAULT NULL,
                plan VARCHAR(50) NOT NULL,
                employee_count INT NOT NULL,
                amount_paise INT NOT NULL,
                company_name VARCHAR(200) NOT NULL,
                subdomain VARCHAR(100) NOT NULL,
                admin_username VARCHAR(100) NOT NULL,
                admin_email VARCHAR(200) NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'created',
                tenant_id INT DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                paid_at TIMESTAMP DEFAULT NULL
            )
        """)
        # Company email domain, carried from create_order() through to
        # verify_payment() (where provision_tenant() actually runs) since
        # the tenant's own company_settings row doesn't exist yet at
        # create_order() time.
        cur.execute("ALTER TABLE payment_orders ADD COLUMN IF NOT EXISTS email_domain VARCHAR(255) DEFAULT NULL")
        # Company logo, uploaded on the signup form and staged here at
        # create_order() time (before any tenant/company_settings row
        # exists) -- verify_payment() reads it back and hands it to
        # provision_tenant() once the tenant schema is actually created.
        cur.execute("ALTER TABLE payment_orders ADD COLUMN IF NOT EXISTS logo_path VARCHAR(255) DEFAULT NULL")
        # Links a payment_orders row back to the tenant_applications row it
        # was raised from, once payment moves to after admin approval (see
        # tenant_applications below) -- nullable since platform-admin-created
        # tenants (platform_admin.py) and the free/manual signup path never
        # go through payment_orders at all.
        cur.execute("ALTER TABLE payment_orders ADD COLUMN IF NOT EXISTS application_id INT DEFAULT NULL")
        # Gated company signup: a prospective tenant now goes through this
        # pending-application state machine (email OTP -> KYC document
        # upload -> manual platform-admin review) before provision_tenant()
        # is ever called, instead of being provisioned instantly from the
        # signup form. status: started -> otp_verified -> pending_review ->
        # approved | approved_pending_payment -> provisioned, or terminal
        # rejected / expired. admin_password_hash is the ONLY form the
        # password is ever stored in during the (possibly multi-day) pending
        # window -- provision_tenant() was changed to accept a pre-hashed
        # password precisely so plaintext never sits here waiting on review.
        # access_token_hash: a random opaque token (secrets.token_urlsafe)
        # is generated once at application-start and returned to the caller
        # (web: stashed in session; mobile: held by the app for the rest of
        # the signup flow) -- every later step (verify OTP, upload
        # documents, check status) must present it, hashed the same way
        # api_tokens are (utils/auth.py's _hash_token). This is what stops
        # someone from guessing a sequential application id and hijacking
        # or peeking at someone else's in-progress signup, on either
        # platform, without needing a session cookie mobile doesn't have.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tenant_applications (
                id SERIAL PRIMARY KEY,
                company_name VARCHAR(200) NOT NULL,
                subdomain VARCHAR(100) NOT NULL,
                admin_username VARCHAR(100) NOT NULL,
                admin_email VARCHAR(200) NOT NULL,
                admin_password_hash VARCHAR(255) NOT NULL,
                email_domain VARCHAR(255) DEFAULT NULL,
                employee_count INT DEFAULT NULL,
                payment_option VARCHAR(20) NOT NULL DEFAULT 'manual',
                logo_path VARCHAR(255) DEFAULT NULL,

                access_token_hash VARCHAR(64) NOT NULL,
                otp_code_hash VARCHAR(64) DEFAULT NULL,
                otp_expires_at TIMESTAMP DEFAULT NULL,
                otp_attempts SMALLINT NOT NULL DEFAULT 0,
                email_verified_at TIMESTAMP DEFAULT NULL,

                doc_registration_cert VARCHAR(500) DEFAULT NULL,
                doc_address_proof VARCHAR(500) DEFAULT NULL,
                doc_visiting_card VARCHAR(500) DEFAULT NULL,
                doc_name_board_photo VARCHAR(500) DEFAULT NULL,
                documents_submitted_at TIMESTAMP DEFAULT NULL,

                status VARCHAR(30) NOT NULL DEFAULT 'started',
                reviewed_by VARCHAR(100) DEFAULT NULL,
                reviewed_at TIMESTAMP DEFAULT NULL,
                rejection_reason VARCHAR(1000) DEFAULT NULL,
                tenant_id INT DEFAULT NULL,

                source_ip VARCHAR(45) DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tenant_applications_status ON tenant_applications (status, created_at)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tenant_applications_email ON tenant_applications (admin_email)")
        # Business-registration identifier -- see tenants.gst_number above
        # for why this exists; carried on the application row first and
        # copied onto tenants.gst_number by provision_tenant() once approved.
        cur.execute("ALTER TABLE tenant_applications ADD COLUMN IF NOT EXISTS gst_number VARCHAR(20) DEFAULT NULL")
        # A free registration a platform admin started from the dashboard
        # (/create_org?free=1, blueprints/org.py): the same wizard -- email
        # code, documents -- with no payment step, provisioned as a normal
        # manually-invoiced company instead of a capped self-serve trial.
        cur.execute("ALTER TABLE tenant_applications ADD COLUMN IF NOT EXISTS free_registration BOOLEAN "
                    "NOT NULL DEFAULT FALSE")
        # The admin's mobile number, asked for with their email and password
        # on the web signup's first step; copied onto the new company's
        # company_settings.contact_phone when it's provisioned.
        cur.execute("ALTER TABLE tenant_applications ADD COLUMN IF NOT EXISTS admin_mobile VARCHAR(20) DEFAULT NULL")
        # Tracks KYC document review progress SEPARATELY from `status` above.
        # `status` used to double as both "has this application been
        # provisioned" AND "where's the KYC review at" -- that stopped
        # working once every self-serve signup provisions instantly right
        # after OTP verification (blueprints/org.py's
        # _provision_application_instantly()), before any document is even
        # uploaded: an application can now be status='provisioned' (has a
        # live tenant) while doc_review_status is anywhere from
        # 'pending_documents' through 'approved'/'rejected'. Values (no DB
        # CHECK, app-level enforced -- matches this table's existing
        # status/payment_option convention, neither of which has one
        # either): pending_documents -> pending_review -> approved | rejected.
        cur.execute("ALTER TABLE tenant_applications ADD COLUMN IF NOT EXISTS doc_review_status VARCHAR(20) NOT NULL DEFAULT 'pending_documents'")
        # Automated document verification (utils/document_verification.py)
        # -- a durable job queue modeled on utils/email_utils.py's
        # email_queue (same reasoning: silently losing this job would
        # strand a real applicant behind the login gate forever). NULL
        # until all 4 documents are uploaded (_save_application_documents()
        # sets 'pending' at that point); 'processing' while a worker has
        # claimed it; 'done' once an outcome was applied (approved,
        # rejected, OR left at doc_review_status='pending_review' for a
        # human -- 'done' means "the automated attempt finished", not
        # "auto-approved"); 'failed' after verification_attempts exhausts
        # its retry budget (falls back to the manual queue either way).
        cur.execute("ALTER TABLE tenant_applications ADD COLUMN IF NOT EXISTS verification_job_status VARCHAR(20) DEFAULT NULL")
        cur.execute("ALTER TABLE tenant_applications ADD COLUMN IF NOT EXISTS verification_attempts INT NOT NULL DEFAULT 0")
        cur.execute("ALTER TABLE tenant_applications ADD COLUMN IF NOT EXISTS verification_error TEXT DEFAULT NULL")
        # When a worker claimed the job; lets jobs stranded in 'processing' by a
        # crashed worker go back to the queue (QA SCALE-07).
        cur.execute("ALTER TABLE tenant_applications ADD COLUMN IF NOT EXISTS verification_claimed_at TIMESTAMP DEFAULT NULL")
        # Raw structured extraction result (gst_number/pan/cin/company_name/
        # address plus per-field legibility) -- kept even for an
        # inconclusive/manual-fallback outcome so a human reviewer in
        # platform_admin.py's queue isn't starting from zero context.
        cur.execute("ALTER TABLE tenant_applications ADD COLUMN IF NOT EXISTS ocr_extraction JSONB DEFAULT NULL")
        # Internal-only record of a signup blocked because its company_name
        # matched an existing tenant. Deliberately a SEPARATE table from
        # tenant_applications (rather than a flag/column on it) so the real
        # conflicting tenant's identity can never be joined into any
        # registrant-facing view -- it is only ever read by the platform-admin
        # duplicate-alerts screen (blueprints/platform_admin.py).
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tenant_duplicate_alerts (
                id SERIAL PRIMARY KEY,
                application_id INT DEFAULT NULL,
                attempted_company_name VARCHAR(200) NOT NULL,
                attempted_admin_email VARCHAR(200) NOT NULL,
                conflicting_tenant_id INT NOT NULL,
                conflicting_company_name VARCHAR(200) NOT NULL,
                conflicting_admin_email VARCHAR(200) DEFAULT NULL,
                match_type VARCHAR(20) NOT NULL DEFAULT 'exact',
                acknowledged SMALLINT NOT NULL DEFAULT 0,
                acknowledged_by VARCHAR(100) DEFAULT NULL,
                acknowledged_at TIMESTAMP DEFAULT NULL,
                source_ip VARCHAR(45) DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tenant_duplicate_alerts_ack ON tenant_duplicate_alerts (acknowledged, created_at)")
        # What the platform admin did about an alert beyond acknowledging it
        # ('blocked'); NULL for a plain acknowledgement or a new alert.
        cur.execute("ALTER TABLE tenant_duplicate_alerts ADD COLUMN IF NOT EXISTS action_taken VARCHAR(20) DEFAULT NULL")
        # Emails and source IPs a platform admin has blocked from starting a
        # new company (the duplicate-alerts page). Every signup entry point
        # checks this first: blueprints/org/duplicates.signup_block_for().
        # Emails are stored lowercased.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS signup_blocks (
                id SERIAL PRIMARY KEY,
                kind VARCHAR(10) NOT NULL,
                value VARCHAR(200) NOT NULL,
                reason VARCHAR(300) DEFAULT NULL,
                alert_id INT DEFAULT NULL,
                blocked_by VARCHAR(100) DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (kind, value)
            )
        """)
        # Razorpay orders for an EXISTING tenant buying more employee seats
        # after signup (blueprints/seats.py) -- separate from payment_orders
        # above (that table stages a brand-new tenant that doesn't exist yet;
        # this one always references an already-provisioned tenant_schema).
        # Paid orders top up that tenant's own company_settings.paid_employee_slots
        # once verify_payment() confirms the signature, the same seat cap
        # add_employee_seat_cap_check() (utils/helpers.py) enforces at
        # employee-registration time.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS seat_topup_orders (
                id SERIAL PRIMARY KEY,
                tenant_schema VARCHAR(100) NOT NULL,
                company_name VARCHAR(200) NOT NULL,
                razorpay_order_id VARCHAR(100) UNIQUE NOT NULL,
                razorpay_payment_id VARCHAR(100) DEFAULT NULL,
                seats_purchased INT NOT NULL,
                amount_paise INT NOT NULL,
                requested_by VARCHAR(100) DEFAULT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'created',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                paid_at TIMESTAMP DEFAULT NULL
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_seat_topup_orders_tenant ON seat_topup_orders (tenant_schema, created_at)")
        # Singleton row (id=1) caching the one shared Razorpay Plan ID used
        # for every tenant's monthly per-employee auto-debit subscription
        # (blueprints/auto_debit.py) -- created once via the Plans API on
        # first enrollment rather than requiring manual Razorpay-dashboard
        # setup, then reused by every tenant's own Subscription (which
        # carries that tenant's `quantity` = employee count).
        cur.execute("""
            CREATE TABLE IF NOT EXISTS billing_config (
                id SMALLINT PRIMARY KEY DEFAULT 1,
                razorpay_plan_id VARCHAR(100) DEFAULT NULL,
                CHECK (id = 1)
            )
        """)
        cur.execute("INSERT INTO billing_config (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
        # One row per tenant that has ever enrolled in monthly auto-debit
        # (blueprints/auto_debit.py). status='pending' until the Razorpay
        # Checkout subscription-authorization round-trip confirms via
        # /api/auto_debit/confirm; 'active' is billed going forward by
        # Razorpay's own recurring engine (or, in demo mode, by this app's
        # own simulated monthly cron -- see sync_and_bill_auto_debit()).
        # quantity_synced tracks what Razorpay's subscription was last told
        # the headcount is, so the daily sync job only PATCHes when it
        # actually changed.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS auto_debit_mandates (
                id SERIAL PRIMARY KEY,
                tenant_schema VARCHAR(100) UNIQUE NOT NULL,
                company_name VARCHAR(200) NOT NULL,
                razorpay_customer_id VARCHAR(100) DEFAULT NULL,
                razorpay_subscription_id VARCHAR(100) DEFAULT NULL,
                quantity_synced INT NOT NULL DEFAULT 0,
                status VARCHAR(20) NOT NULL DEFAULT 'pending',
                requested_by VARCHAR(100) DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                activated_at TIMESTAMP DEFAULT NULL,
                cancelled_at TIMESTAMP DEFAULT NULL
            )
        """)
        # Set TRUE on every currently-active mandate when the platform admin
        # changes the per-employee rate (blueprints/platform_admin.py's
        # platform_admin_set_rate()) -- Razorpay Plans are immutable, so an
        # existing subscription keeps charging its original rate forever
        # otherwise. Checked by the subscription.charged webhook handler
        # (blueprints/auto_debit.py's _handle_subscription_charged()): once
        # a flagged mandate's current cycle is paid, that subscription is
        # cancelled and the tenant is emailed to re-authorize a fresh one on
        # the new rate -- migration happens at the subscriber's own next
        # renewal, never mid-cycle.
        cur.execute("ALTER TABLE auto_debit_mandates ADD COLUMN IF NOT EXISTS needs_rate_migration BOOLEAN NOT NULL DEFAULT FALSE")
        # A mandate authorized with UPI Autopay or e-mandate can never change
        # its amount -- Razorpay refuses the quantity update for those payment
        # methods -- so a new headcount needs a new authorization
        # (blueprints/auto_debit.py). fixed_amount: Razorpay said so.
        # pending_*: the replacement subscription being authorized; the
        # current one keeps billing until it's confirmed, then is cancelled at
        # its cycle end while the new one starts at pending_start_at (epoch
        # seconds; NULL = now). reauth_notified_quantity: the headcount the
        # admins were last emailed about, so the daily job tells them once.
        cur.execute("ALTER TABLE auto_debit_mandates ADD COLUMN IF NOT EXISTS fixed_amount BOOLEAN NOT NULL DEFAULT FALSE")
        cur.execute("ALTER TABLE auto_debit_mandates ADD COLUMN IF NOT EXISTS pending_subscription_id VARCHAR(100) DEFAULT NULL")
        cur.execute("ALTER TABLE auto_debit_mandates ADD COLUMN IF NOT EXISTS pending_quantity INT DEFAULT NULL")
        cur.execute("ALTER TABLE auto_debit_mandates ADD COLUMN IF NOT EXISTS pending_start_at BIGINT DEFAULT NULL")
        cur.execute("ALTER TABLE auto_debit_mandates ADD COLUMN IF NOT EXISTS reauth_notified_quantity INT DEFAULT NULL")
        # The billing date a new Auto-Debit's first charge waits for; NULL =
        # it charges when authorized, and that day becomes the plan date.
        cur.execute("ALTER TABLE auto_debit_mandates ADD COLUMN IF NOT EXISTS first_charge_on DATE DEFAULT NULL")
        # 'pending_cancellation' is a legal status value alongside the ones
        # documented above -- set by /api/auto_debit/cancel when called with
        # at_period_end=true (blueprints/auto_debit.py). The mandate keeps
        # billing normally until Razorpay's subscription.cancelled webhook
        # fires at the end of the current cycle, which is what actually
        # flips status to 'cancelled'.
        # One row per successfully (or unsuccessfully) collected monthly
        # auto-debit charge -- written by the Razorpay webhook
        # (subscription.charged / payment.failed) in real mode, or by the
        # simulated monthly cron in demo mode. Visible to the tenant
        # (Settings -> Billing history, templates/settings/_fin_billing.html) and to the
        # Platform Admin dashboard (recurring-billing feed).
        cur.execute("""
            CREATE TABLE IF NOT EXISTS monthly_invoices (
                id SERIAL PRIMARY KEY,
                tenant_schema VARCHAR(100) NOT NULL,
                company_name VARCHAR(200) NOT NULL,
                employee_count INT NOT NULL,
                amount_paise INT NOT NULL,
                razorpay_payment_id VARCHAR(100) DEFAULT NULL,
                razorpay_subscription_id VARCHAR(100) DEFAULT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'paid',
                billing_period DATE NOT NULL,
                failure_reason VARCHAR(255) DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_monthly_invoices_tenant ON monthly_invoices (tenant_schema, billing_period)")
        # Lets blueprints/billing_dunning.py's payment.captured webhook find
        # the pending row it staged at order-creation time before a
        # razorpay_payment_id even exists yet -- the recurring auto-debit
        # path above never needed this column since its webhook arrives
        # already carrying a subscription_id to look up by instead.
        cur.execute("ALTER TABLE monthly_invoices ADD COLUMN IF NOT EXISTS razorpay_order_id VARCHAR(100) DEFAULT NULL")
        # Exact per-employee rate applied to this specific charge, captured
        # at charge time -- amount_paise/employee_count already implies it,
        # but storing it explicitly keeps the audit trail correct even if
        # the platform-wide rate changes later (get_per_employee_paise() is
        # a live, mutable read; this column is a frozen historical fact).
        cur.execute("ALTER TABLE monthly_invoices ADD COLUMN IF NOT EXISTS rate_paise INT DEFAULT NULL")
        # Real DB-level guarantee against double-processing a retried
        # Razorpay webhook (subscription.charged / payment.captured), on top
        # of the existing check-then-write idiom in _record_charge() /
        # _mark_invoice_paid_and_unlock() -- partial index since most rows
        # (pending orders, demo charges) never get a real payment id.
        cur.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_monthly_invoices_payment_id ON monthly_invoices "
            "(razorpay_payment_id) WHERE razorpay_payment_id IS NOT NULL")
        # GST tax invoices (utils/tax_invoice.py): one per successful payment
        # of any kind (signup, seat top-up, monthly charge). Everything shown
        # on the PDF is frozen here at issue time -- seller and buyer details,
        # amounts, tax split -- so a later address/rate/GSTIN change never
        # rewrites an invoice already sent. invoice_no is sequential per
        # Indian financial year (invoice_counters), as GST invoices must be.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tax_invoices (
                id SERIAL PRIMARY KEY,
                invoice_no VARCHAR(30) UNIQUE NOT NULL,
                kind_key VARCHAR(20) NOT NULL,
                source_id INT NOT NULL,
                tenant_schema VARCHAR(100) DEFAULT NULL,
                issued_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                data TEXT NOT NULL,
                UNIQUE (kind_key, source_id)
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tax_invoices_tenant ON tax_invoices (tenant_schema, issued_at)")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS invoice_counters (
                financial_year VARCHAR(9) PRIMARY KEY,
                last_no INT NOT NULL DEFAULT 0
            )
        """)
        # Lightweight traffic counter for the public marketing pages
        # (landing page, get-started, create_org) -- one row per
        # (path, day), incremented via ON CONFLICT below rather than one
        # row per visit, so this stays cheap regardless of traffic volume.
        # No cookies/fingerprinting/IP storage -- just a count.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS page_views (
                id SERIAL PRIMARY KEY,
                path VARCHAR(255) NOT NULL,
                view_date DATE NOT NULL,
                count INT NOT NULL DEFAULT 0,
                UNIQUE(path, view_date)
            )
        """)
        # "Request info" / contact-form submissions from the public landing
        # page (templates/landing.html) -- visitors not ready to
        # self-register yet, surfaced to the Platform Admin dashboard for
        # manual follow-up.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS leads (
                id SERIAL PRIMARY KEY,
                name VARCHAR(200) NOT NULL,
                email VARCHAR(200) NOT NULL,
                company_name VARCHAR(200) DEFAULT NULL,
                message TEXT DEFAULT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'new',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Pre-existing leads tables created before phone existed --
        # CREATE TABLE IF NOT EXISTS above is a no-op against them.
        cur.execute("ALTER TABLE leads ADD COLUMN IF NOT EXISTS phone VARCHAR(30) DEFAULT NULL")
        # Product feedback / star ratings from the public landing page
        # (templates/landing.html's #feedback form -> POST /api/feedback,
        # blueprints/org.py). Separate table from leads above -- this is
        # unsolicited product input from anyone (existing customer,
        # prospect, or neither), not a sales inquiry, so it carries no
        # name/company/status-workflow, just what the form actually asks
        # for. Surfaced read-only on the Platform Admin dashboard
        # (blueprints/platform_admin.py's _recent_feedback()).
        cur.execute("""
            CREATE TABLE IF NOT EXISTS feedback (
                id SERIAL PRIMARY KEY,
                feedback_type VARCHAR(50) NOT NULL DEFAULT 'Feature Request',
                rating SMALLINT DEFAULT NULL,
                email VARCHAR(200) DEFAULT NULL,
                message TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Singleton row (id=1) holding the platform operator's own monthly
        # running costs -- there's no API that can discover real AWS/
        # maintenance spend automatically, so these are admin-entered and
        # compared against MRR to drive the Platform Admin dashboard's
        # Profit & Loss bar and pricing-adjustment suggestion.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS platform_costs (
                id SMALLINT PRIMARY KEY DEFAULT 1,
                monthly_aws_paise INT NOT NULL DEFAULT 0,
                monthly_maintenance_paise INT NOT NULL DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                CHECK (id = 1)
            )
        """)
        cur.execute("INSERT INTO platform_costs (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
        # Same singleton row now also carries the flat per-employee billing
        # rate -- was a hardcoded Python constant (utils/plan_limits.py's
        # PER_EMPLOYEE_PAISE, kept as the DEFAULT/seed value and as a
        # fail-safe fallback), moved here so the platform admin can change
        # it at runtime and have every price calculation pick it up on the
        # next read (utils/plan_limits.py's get_per_employee_paise(), 30s
        # cache) -- no redeploy needed.
        cur.execute("ALTER TABLE platform_costs ADD COLUMN IF NOT EXISTS per_employee_paise INT NOT NULL DEFAULT 9900")
        # Both default 0 -- utils/plan_limits.py's calculate_price() formula
        # (base_fee + employee_count*rate, floored at minimum_monthly) is
        # byte-identical to the old flat-rate-only behavior until a
        # platform admin explicitly sets one of these (blueprints/
        # platform_admin.py's platform_admin_set_rate()).
        cur.execute("ALTER TABLE platform_costs ADD COLUMN IF NOT EXISTS base_fee_paise INT NOT NULL DEFAULT 0")
        cur.execute("ALTER TABLE platform_costs ADD COLUMN IF NOT EXISTS minimum_monthly_paise INT NOT NULL DEFAULT 0")
        # ── Mini-CRM: per-company internal notes + a support-ticket queue ──
        # (blueprints/platform_admin.py's company profile / tickets pages).
        # Both key off tenants.id, not tenant_schema, so a note/ticket
        # survives even if the tenant itself is later deleted (platform_
        # admin_delete_tenant()) -- same "billing history outlives the
        # tenant row" posture payment_orders etc. already have, useful for
        # "why did we delete this account" context later.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tenant_notes (
                id SERIAL PRIMARY KEY,
                tenant_id INT NOT NULL,
                author VARCHAR(100) NOT NULL,
                note VARCHAR(4000) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tenant_notes_tenant ON tenant_notes (tenant_id, created_at DESC)")
        # Trackable support requests, distinct from the existing real-time
        # chat_messages panel (that's for back-and-forth conversation; this
        # is for something with a lifecycle -- status, priority, and a
        # resolution timestamp -- that the platform admin can report on
        # across every company, not just read in the moment).
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tenant_support_tickets (
                id SERIAL PRIMARY KEY,
                tenant_id INT NOT NULL,
                subject VARCHAR(200) NOT NULL,
                description VARCHAR(4000) NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'open',
                priority VARCHAR(10) NOT NULL DEFAULT 'normal',
                created_by VARCHAR(100) DEFAULT NULL,
                resolved_at TIMESTAMP DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tenant_tickets_tenant ON tenant_support_tickets (tenant_id, created_at DESC)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tenant_tickets_status ON tenant_support_tickets (status, created_at DESC)")
        # _set_updated_at() is normally only created per-tenant-schema (init_db()
        # above) -- att_master needs its own copy before a trigger here can
        # reference it, since Postgres resolves the function name via
        # att_master's own search_path, not a tenant schema's.
        cur.execute(_UPDATED_AT_TRIGGER_FN)
        _attach_updated_at_trigger(cur, "tenant_support_tickets")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tenant_ticket_comments (
                id SERIAL PRIMARY KEY,
                ticket_id INT NOT NULL,
                author VARCHAR(100) NOT NULL,
                comment VARCHAR(2000) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_ticket_comments_ticket ON tenant_ticket_comments (ticket_id, created_at)")
        # Company-admin Profile page's Support Tickets tab makes this table
        # two-way (previously platform-admin-authored only) -- linked_ticket_id
        # is how a closed ticket points at the fresh ticket raised to follow
        # up on it (closed tickets can't just be reopened by a reply), and
        # author_kind tells the thread which side wrote each comment. No FK
        # constraint, matching every other cross-table reference in this
        # schema (e.g. payment_orders.application_id) -- app-level only.
        cur.execute("ALTER TABLE tenant_support_tickets ADD COLUMN IF NOT EXISTS linked_ticket_id INT DEFAULT NULL")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tenant_tickets_linked ON tenant_support_tickets (linked_ticket_id)")
        cur.execute("ALTER TABLE tenant_ticket_comments ADD COLUMN IF NOT EXISTS author_kind VARCHAR(20) NOT NULL DEFAULT 'platform_admin'")
        # Screenshots and documents attached to a ticket (comment_id NULL)
        # or to one reply on it, by either side (utils/support_tickets.py).
        # The file itself is encrypted under private_uploads/support_tickets/.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tenant_ticket_attachments (
                id SERIAL PRIMARY KEY,
                ticket_id INT NOT NULL,
                comment_id INT DEFAULT NULL,
                original_name VARCHAR(255) NOT NULL,
                stored_ref VARCHAR(500) NOT NULL,
                content_type VARCHAR(100) DEFAULT NULL,
                size_bytes INT DEFAULT NULL,
                uploaded_by VARCHAR(100) DEFAULT NULL,
                uploader_kind VARCHAR(20) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_ticket_attachments_ticket ON tenant_ticket_attachments (ticket_id)")
        # One row per scheduled-job run, claimed by whichever process gets
        # there first -- every gunicorn worker runs the scheduler, and the
        # primary key is what makes each nightly job run once (utils/
        # job_runs.py, QA SCALE-01).
        cur.execute("""
            CREATE TABLE IF NOT EXISTS scheduler_job_runs (
                job_id      VARCHAR(100) NOT NULL,
                fire_minute TIMESTAMP    NOT NULL,
                claimed_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (job_id, fire_minute)
            )
        """)
        db.commit()
        cur.close()
        db.close()
    except Exception as _e:
        app_log.warning("init_master_db failed (non-fatal for single-tenant mode): %s", _e)
    _init_master_auth_hardening()


def _init_master_auth_hardening():
    """att_master objects for the login/billing hardening fixes, kept in
    their own try block so a failure here can't roll back the registry
    setup above. Idempotent (IF NOT EXISTS-guarded).

    - login_otp_challenges: platform-admin emailed-login-code store
      (utils/login_otp.py), purged of expired rows on every boot.
    - tenant_applications.pending_subscription_id: the one Razorpay
      subscription a trial applicant's confirm step may complete
      (blueprints/org.py).
    - login_attempts: the platform console's failed sign-ins and lockouts
      (blueprints/platform_admin/auth.py), the same table every company
      schema has for its own."""
    from utils.login_otp import CREATE_TABLE_SQL, CREATE_INDEX_SQL, PURGE_EXPIRED_SQL
    try:
        db = get_master_db()
        cur = db.cursor()
        cur.execute(CREATE_TABLE_SQL)
        cur.execute(CREATE_INDEX_SQL)
        cur.execute(PURGE_EXPIRED_SQL)
        cur.execute(
            "ALTER TABLE tenant_applications ADD COLUMN IF NOT EXISTS pending_subscription_id VARCHAR(64) DEFAULT NULL"
        )
        cur.execute("""
            CREATE TABLE IF NOT EXISTS login_attempts (
                id SERIAL PRIMARY KEY,
                identifier VARCHAR(150) NOT NULL,
                attempt_type VARCHAR(20) DEFAULT 'admin',
                failed_count INT DEFAULT 0,
                last_attempt TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                locked_until TIMESTAMP DEFAULT NULL,
                UNIQUE (identifier, attempt_type)
            )
        """)
        db.commit()
        cur.close()
        db.close()
    except Exception as _e:
        app_log.warning("init_master_db auth hardening failed: %s", _e, exc_info=True)
    _init_master_soc_tables()


def _init_master_soc_tables():
    """SOC console tables (migrations/soc_tables.py), in their own try block
    for the same reason as the step above: a failure here must not roll back
    registry setup, and the app must still boot without the SOC console."""
    from migrations.soc_tables import ensure_soc_tables
    try:
        db = get_master_db()
        cur = db.cursor()
        ensure_soc_tables(cur)
        db.commit()
        cur.close()
        db.close()
    except Exception as _e:
        app_log.warning("init_master_db SOC tables failed: %s", _e, exc_info=True)
    _init_master_rls()
    _init_master_telemetry_tables()
    _init_master_siem_tables()


def _init_master_siem_tables():
    """SIEM ingest tables (migrations/siem_tables.py), in their own try block
    like the SOC tables above: a failure here must not roll back registry
    setup, and the app must still boot without the SIEM collector channel."""
    from migrations.siem_tables import STATEMENTS as SIEM_STATEMENTS
    try:
        db = get_master_db()
        cur = db.cursor()
        for stmt in SIEM_STATEMENTS:
            cur.execute(stmt)
        db.commit()
        cur.close()
        db.close()
    except Exception as _e:
        app_log.warning("init_master_db SIEM tables failed: %s", _e, exc_info=True)


def _init_master_rls():
    """Row-level security on the shared registry tables (migrations/
    row_level_security.py) -- the defence-in-depth layer behind the app's
    own tenant scoping. Own try block: a failure here must not roll back
    registry setup, and RLS only bites once the DB role split is on."""
    from migrations.row_level_security import init_row_level_security
    try:
        db = get_master_db()
        cur = db.cursor()
        init_row_level_security(cur, db)
        cur.close()
        db.close()
    except Exception as _e:
        app_log.warning("init_master_db RLS failed: %s", _e, exc_info=True)


def _init_master_telemetry_tables():
    """Request telemetry tables (migrations/telemetry_tables.py), in their own
    try block: the app must still boot without them."""
    from migrations.telemetry_tables import ensure_telemetry_tables
    try:
        db = get_master_db()
        cur = db.cursor()
        ensure_telemetry_tables(cur)
        db.commit()
        cur.close()
        db.close()
    except Exception as _e:
        app_log.warning("init_master_db telemetry tables failed: %s", _e, exc_info=True)
