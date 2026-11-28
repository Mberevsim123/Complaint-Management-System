# Smart Complaint — Enterprise Complaint Management with the Atlas AI Agent

A Flask platform for receiving, routing, tracking and resolving complaints. Complainants talk to
**Atlas**, an AI service agent that uses **Groq** and **Gemini**, and switches to an offline rules
engine whenever neither provider is available. Staff work tickets in a portal where each role sees
only what it's allowed to.

---

## Quick start

```bash
./run.sh                    # macOS / Linux: creates venv, installs deps, writes .env, starts on :5000
# Windows: double-click run.bat
```

Open http://127.0.0.1:5000. On first run with an **empty** database, a super admin is created from
`ADMIN_EMAIL` / `ADMIN_PASSWORD` in `.env`. If `ADMIN_PASSWORD` is empty, a one-time password is printed
to the server log. **Every bootstrap or staff-created account must change its password at first sign-in.**
An existing database that still uses the old published password (`Admin@123`) is detected automatically
and forced to change it.

```bash
venv/bin/python -m pytest      # 104 tests
venv/bin/ruff check .          # lint
```

## Architecture

```
app/
├── ai/            Provider adapters (Groq, Gemini) · failover chain · circuit breakers · PII redaction · validated JSON tasks
├── agent/         Atlas: sensors → layered cognition (reactive / proactive / social) → actuators
├── chatbot/       Offline NLP rules engine (always-on fallback + safety floor)
├── core/          Logging with request IDs · security headers & CSP · health probes · schema sync · scheduler
├── security/      RBAC · password policy · hashed tokens · upload content validation
├── services/      Business logic: complaints workflow, SLA, analytics, learning loop, notifications, mail, files, search, copilot
├── routes/        Thin HTTP layer (auth, user, admin, api, files)
└── templates/     Jinja views (no inline scripts, so the CSP stays strict)
migrations/        Alembic migrations (production schema management)
```

### How Atlas thinks
| Stage | What happens |
|---|---|
| **Sense** | Rules sensors read entities, tone/urgency/danger signals, knowledge-base matches, the user's tickets and deadlines, and time of day. The **language sensor** (Groq → Gemini) is called *only when the rules are unsure* and returns intent, category, priority, sentiment, summary, title, a rationale and the message's language. |
| **Fuse** | AI output is checked against fixed allowed values before use. The AI **can raise urgency but never lower it**. Danger signals from the rules always win. |
| **Decide** | *Reactive:* safety reflex and the conversation stage. *Proactive:* staff updates, offers to escalate overdue tickets, duplicate detection, follow-up questions for missing details, remembering a **second issue mentioned mid-draft** and opening it after submission. *Social:* empathy, names, small talk. |
| **Act** | Actuators are the only code that changes data: `ticket.create · ticket.lookup · ticket.list · ticket.escalate · memory.log`. |

Questions are answered by the AI using **only** knowledge-base articles and the user's own ticket facts. Ticket IDs that
don't belong to the user are removed from answers. When the AI is unavailable, everything still works on rules.

### AI providers
* Order: `LLM_PROVIDER` first, then `LLM_PROVIDER_ORDER`. Each provider also has fallback models.
* A model that times out or returns 503 is skipped for 60 s. An invalid key (401/403) disables that provider for 10 minutes.
* Each call has a time limit (`AI_TIMEOUT_SECONDS`), and the whole fallback chain has an overall budget (`AI_TOTAL_BUDGET_SECONDS`).
* Emails and phone numbers are masked before any text leaves the server (`AI_REDACT_PII=true`).
* `flask ai-check` sends a probe through the chain. `/readyz` reports circuit-breaker state.

## Roles & permissions

| Role | Can |
|---|---|
| **user** | File, track, reply, rate (1–5) and reopen (within `REOPEN_WINDOW_DAYS`) their own tickets |
| **staff** | Work tickets of **their own department**, respond, add internal notes, assign tickets to themselves |
| **admin** | All tickets, assignment, bulk actions, merging, re-categorising, users, catalog, reports, exports, audit log |
| **super_admin** | Everything, plus admin accounts, system settings and data purges. The last super admin can't be removed. |

## Ticket workflow

`Pending → Under Review → In Progress → (Awaiting User) → Resolved / Closed → (Reopened)`

* **SLA** targets by priority: Critical 24 h · High 48 h · Medium 72 h · Low 120 h.
* **Awaiting User** pauses the clock. A reply from the complainant resumes it and credits the waiting time back.
* **SLA scanner** (`flask sla-scan`, or the built-in scheduler) flags each breach exactly once and alerts the assignee,
  department staff and admins. It's safe to run on several workers at once.
* **Internal notes** are never shown to complainants. **Merge** closes a duplicate and links it to the surviving ticket.
* **Learning loop:** when staff correct a category, the correction is stored. Words that come up repeatedly in corrections
  improve the offline classifier, and recent corrections are given to the AI as examples.
* **Copilot:** on any ticket, staff get a case summary, a suggested next step and a draft reply, with a rules-based
  fallback when AI is unavailable.

## Security

* CSRF protection on every form and on the chat API. Strict CSP (no inline scripts), HSTS in production,
  `nosniff`, `frame-ancestors 'none'`.
* Password resets go **by email only**. Only a SHA-256 hash of the token is stored, it works once and expires.
  The response is the same whether or not the account exists, and reset requests are rate-limited.
* Failed logins lock the account temporarily (per account and per IP, stored in the database). Changing or resetting a
  password, or suspending an account, signs out every other session.
* Attachments are stored outside `static/` and served only to the owner, the right department's staff, or admins.
  Files are checked by their **content** (file signature), not just their extension.
* Spreadsheet exports guard against formula injection. Chat and copilot endpoints are rate-limited.

## Production deployment

> **Railway + CI/CD: see [DEPLOYMENT.md](DEPLOYMENT.md).** Every push runs lint, tests, PostgreSQL migrations, a dependency
> audit and a container build. Only a fully green `main` deploys, followed by a production health check.
> Observability: JSON logs with request IDs, Prometheus `/metrics` (token-protected), a Grafana dashboard and alert
> rules in `ops/`, and optional Sentry.

### Generic Docker

```bash
docker build -t smart-complaint .
docker run -p 5000:5000 \
  -e SECRET_KEY=<64 hex chars> -e DATABASE_URL=postgresql://user:pass@db:5432/complaints \
  -e GROQ_API_KEY=... -e GEMINI_API_KEY=... -e MAIL_SERVER=smtp.example.com -e MAIL_USERNAME=... -e MAIL_PASSWORD=... \
  -e PUBLIC_BASE_URL=https://complaints.example.edu -e TRUST_PROXY_HOPS=1 smart-complaint
```

* The container runs as a non-root user, applies migrations (`flask db upgrade`) on start, serves with gunicorn
  (threaded workers), and exposes a `/healthz` health check. `/readyz` checks the database and AI status.
* Schedule `flask sla-scan` every 5 minutes (cron or Kubernetes CronJob) and `flask purge-security-logs` daily.
* Moving an existing SQLite database to Alembic: `flask db stamp head` once, then use `flask db upgrade`.
* Logs are JSON in production, and every line carries the `X-Request-ID`.
* CI (`.github/workflows/ci.yml`) runs lint, the tests, and a migration on a real PostgreSQL 16.

## Operations CLI

| Command | Purpose |
|---|---|
| `flask --app wsgi db upgrade` | Apply migrations |
| `flask --app wsgi sla-scan` | Flag SLA breaches and notify |
| `flask --app wsgi create-admin --email x@y` | Create an admin from the shell |
| `flask --app wsgi ai-check` | Verify the AI provider chain |
| `flask --app wsgi purge-security-logs --days 30` | Remove old login-attempt records |

## Configuration
Every setting is an environment variable. See **`.env.example`** for the full list, with comments.
