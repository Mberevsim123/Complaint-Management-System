# Production deployment — Railway

**Pipeline:** `git push main` → GitHub Actions runs **lint · tests · PostgreSQL migrations · dependency audit · container build**
→ only if every job passes → **deploy to Railway** → **post-deploy health check**. A failing test never reaches production.

```
push ─┬─ Lint ──────────────┐
      ├─ Tests (104) ───────┤
      ├─ Migrations (PG 16) ├──► Deploy to Railway ──► /readyz smoke test
      ├─ Dependency audit ──┤        (main only)
      └─ Container build ───┘
```

---

## 0. Zero-config boot — what the app sets up by itself on Railway

The container detects Railway (`RAILWAY_*` variables) and fills in everything you haven't set. **Explicit variables
always take priority.**

| Setting | Automatic value on Railway |
|---|---|
| `SECRET_KEY` (app key) | Generated **once** (256-bit), stored in the database and shared by every worker, replica and redeploy, so it's unique per installation and logins survive restarts |
| `DATABASE_URL` | `DATABASE_PRIVATE_URL` / `DATABASE_PUBLIC_URL`, otherwise built from `PGHOST`/`PGUSER`/`PGPASSWORD`/`PGDATABASE`, otherwise SQLite on the attached volume |
| `PUBLIC_BASE_URL` | `https://$RAILWAY_PUBLIC_DOMAIN` (used in email links) |
| `UPLOAD_FOLDER` | `$RAILWAY_VOLUME_MOUNT_PATH/uploads` |
| `APP_ENV`, `TRUST_PROXY_HOPS`, `LOG_JSON`, `SCHEDULER_ENABLED`, `APP_VERSION` | `production`, `1`, `true`, `true`, the git commit SHA |
| First super admin | `ADMIN_EMAIL`/`ADMIN_PASSWORD` if set, otherwise `admin@example.com` with a **one-time password printed in the deploy logs** (must be changed at first sign-in) |

**Minimum for a durable production setup:** add a PostgreSQL service and give the web service one variable,
`DATABASE_URL=${{Postgres.DATABASE_URL}}`. Add `GROQ_API_KEY`/`GEMINI_API_KEY` for AI; without them Atlas runs on rules.
Without a database variable or a volume, data is stored in the container and **lost on redeploy** (a warning is logged).

## 1. One-time Railway setup (≈10 minutes)

1. **Create a project** at railway.com → *New Project* → *Deploy from GitHub repo* → `Mberevsim123/Complaint-Management-System`.
2. **Add PostgreSQL**: in the project, *New* → *Database* → *PostgreSQL*. It must be named `Postgres` (the default),
   because the web service references `${{Postgres.DATABASE_URL}}`.
3. **Variables**: open the web service → *Variables* → *Raw Editor* → paste the contents of
   **`deploy/railway.production.env`**. That file is on your machine only and is gitignored; it already contains a freshly
   generated `SECRET_KEY`, a `METRICS_TOKEN`, the first super admin and the AI keys.
   (`.env.production.example` in the repo is the secret-free template.)
4. **Persistent uploads**: service → *Settings* → *Volumes* → *Add volume*, mount path **`/app/instance/uploads`**.
   `RAILWAY_RUN_UID=0` (already in the variables) lets the container write to the volume.
5. **Public URL**: service → *Settings* → *Networking* → *Public Networking* → *Generate Domain*. Use the port from the deploy log line
   `Listening at: http://0.0.0.0:<port>`. Railway injects `PORT=8080`. Don't open `*.railway.internal` in a browser; that's the
   private network address.
6. **Let CI control deploys** (so tests always run first). Pick **one** option:
   * **A — GitHub Actions deploys (recommended):** service → *Settings* → *Source* → **disconnect the repo** so Railway
     doesn't build on its own. Then:
     * Railway → project → *Settings* → *Tokens* → create a **Project token** for the `production` environment.
     * GitHub repo → *Settings* → *Secrets and variables* → *Actions*:
       * **Secret** `RAILWAY_TOKEN` = the project token
       * **Variable** `RAILWAY_SERVICE` = the web service name (e.g. `Complaint-Management-System`)
       * **Variable** `PRODUCTION_URL` = `https://<your-domain>.up.railway.app`
   * **B — Railway autodeploy:** keep the repo connected and turn on **"Wait for CI"** in the service's *Source* settings.
     Railway then deploys only after the GitHub checks pass. Leave `RAILWAY_TOKEN` unset and the Actions deploy job skips itself.

## 2. Deploy

```bash
git push origin main     # pipeline runs; on green it deploys automatically
```

On each deploy Railway runs the **release step** once (`/app/docker-entrypoint.sh release`: `db upgrade` then `bootstrap`),
in a single process **before** any web worker starts, so first-run seeding can never race. Workers re-check the defaults
under a PostgreSQL advisory lock as a second safety net. Gunicorn then serves on `$PORT` and Railway waits for **`/healthz`**.

Every process logs a `boot:` line showing where each setting came from (no secret values), for example
`boot: env=production | database=postgresql (env) | secret_key=database | public_url=https://… (railway) | ai=['groq', 'gemini'] | …`. If the health check fails, the previous version keeps serving traffic.

**First sign-in:** look for `════ SUPER ADMIN CREATED ════` in the deploy logs. Without `ADMIN_*` variables it shows the
one-time password for `admin@example.com`.  `https://<domain>/auth/admin/login` with `ADMIN_EMAIL` / `ADMIN_PASSWORD`. You'll be asked to set a new
password immediately. After that, remove `ADMIN_PASSWORD` from the Railway variables (it's only used on first boot).

## 3. Observability

| Signal | Where |
|---|---|
| **Logs** | Railway → service → *Logs*. One JSON object per line, with `request_id`, `endpoint`, `status`, `duration_ms` and `user_id`. Filter examples: `@level:ERROR`, `"SLOW"`, `@request_id:<id>` (every response also carries an `X-Request-ID` header). |
| **Metrics** | `GET /metrics` with `Authorization: Bearer $METRICS_TOKEN` (returns 404 without it). Scrape it with Grafana Cloud / Prometheus (`ops/prometheus/prometheus.yml`). |
| **Dashboard** | Import `ops/grafana/smart-complaint-dashboard.json`: traffic, error rate, p50/p95 latency, AI calls and latency per provider, AI fallbacks, backlog, SLA breaches, sign-in outcomes. |
| **Alerts** | `ops/prometheus/alerts.yml`: app down, >2 % 5xx, slow p95, AI key rejected, AI fallback spike, overdue backlog growing, SLA breach spike, brute-force pattern, email failures. |
| **Errors** | Set `SENTRY_DSN` to enable Sentry. Form bodies, cookies and auth headers are scrubbed; no personal data is sent. |
| **Health** | `/healthz` (process up, used by Railway) · `/readyz` (database and AI circuit-breaker status). |
| **Platform** | Railway → *Metrics* for CPU, memory and network per deploy. |

Key metrics: `http_requests_total`, `http_request_duration_seconds`, `http_requests_in_flight`, `ai_requests_total{provider,model,outcome}`,
`ai_request_duration_seconds`, `ai_fallback_total`, `complaints_created_total{category,priority,channel}`, `complaints_open`,
`complaints_overdue`, `complaints_by_status`, `sla_breaches_total`, `complaint_escalations_total`, `auth_login_attempts_total{outcome}`,
`agent_turns_total{intent,engine}`, `emails_total{outcome}`, `app_build_info{version}`.

## 4. Operations

| Task | How |
|---|---|
| Roll back | Railway → *Deployments* → pick a previous deploy → *Redeploy* (or `git revert` and push) |
| Run a migration manually | Railway → service → *⋯* → *Run command*: `flask --app wsgi db upgrade` |
| Create another admin | `flask --app wsgi create-admin --email you@x.com` |
| Check AI providers | `flask --app wsgi ai-check` |
| Email | Set `MAIL_SERVER` / `MAIL_USERNAME` / `MAIL_PASSWORD` / `MAIL_FROM` (any SMTP provider: Resend, SendGrid, Mailgun, Gmail app password) |
| Scale | Raise `WEB_CONCURRENCY` (workers) or replicas. The SLA scanner is safe to run on many replicas because each breach is flagged exactly once. |

## 5. Super admin access & recovery

* **Set it with variables (recommended):** `ADMIN_NAME`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`. On the next deploy, if no account
  with `ADMIN_EMAIL` exists it's created as a **super admin**, even when other admins exist. Existing accounts are never
  modified. A password change is required at first sign-in.
* **Railway console** (service → *⋯* → *Run command* / `railway ssh`). These are non-interactive and never print stored passwords:

  | Command | Purpose |
  |---|---|
  | `flask --app wsgi list-admins` | Show admin and staff accounts with their status |
  | `flask --app wsgi create-admin --email you@x.com --name "Your Name"` | Create a super admin (uses `$ADMIN_PASSWORD`, otherwise prints a one-time password) |
  | `flask --app wsgi reset-admin-password --email you@x.com` | Print a new one-time password, sign out old sessions, lift any lockout |

## 6. Rotating secrets
* `SECRET_KEY`: changing it signs everyone out. Generate one with `python -c "import secrets; print(secrets.token_hex(32))"`.
* `METRICS_TOKEN`: update it in Railway and in the Prometheus `credentials_file`.
* AI keys: replace them in Railway. A rejected key raises the `AIKeyRejected` alert, and Atlas keeps working on rules in the meantime.
