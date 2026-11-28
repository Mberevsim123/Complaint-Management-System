"""Application factory."""
from __future__ import annotations

import logging

from flask import Flask, redirect, request, url_for
from flask_login import current_user
from sqlalchemy.exc import OperationalError, ProgrammingError
from werkzeug.middleware.proxy_fix import ProxyFix

from config import AUTO_SECRET, get_config, resolve_secret_key, validate_production

log = logging.getLogger(__name__)

# Endpoints reachable while a password change is pending.
_PASSWORD_CHANGE_ALLOWED = {"auth.change_password", "auth.logout", "static", "health.healthz", "health.readyz"}


def create_app(config_class=None) -> Flask:
    import mimetypes

    mimetypes.add_type("application/manifest+json", ".webmanifest")
    mimetypes.add_type("image/svg+xml", ".svg")
    from app.ai import init_ai
    from app.core.http import init_http
    from app.core.logging import configure_logging
    from app.extensions import csrf, db, login_manager, migrate

    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(config_class or get_config())
    app.config["SECRET_KEY"] = resolve_secret_key(app.config)
    auto_secret = app.config["SECRET_KEY"] == AUTO_SECRET
    if auto_secret:  # temporary until the persistent key is loaded from the database below
        import secrets

        app.config["SECRET_KEY"] = secrets.token_hex(32)
    validate_production(app.config)
    if not app.config.get("UPLOAD_FOLDER"):
        app.config["UPLOAD_FOLDER"] = f"{app.instance_path}/uploads"
    configure_logging(app)
    from app.core.observability import init_error_tracking

    init_error_tracking(app)

    if app.config.get("TRUST_PROXY_HOPS"):
        hops = int(app.config["TRUST_PROXY_HOPS"])
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)

    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    csrf.init_app(app)
    init_ai(app)
    init_http(app)
    from app.core.metrics import init_metrics

    init_metrics(app)
    _register_blueprints(app)
    _register_template_helpers(app)
    _register_guards(app)
    _register_cli(app)

    with app.app_context():
        from app import models  # noqa: F401 - register models with SQLAlchemy
        from app.core.schema import sync_schema
        from app.services.bootstrap_service import seed_defaults
        from app.services.file_service import FileService

        if app.config.get("AUTO_CREATE_SCHEMA"):
            sync_schema(db)
        if auto_secret:
            from app.core.app_key import ensure_persistent_secret

            ensure_persistent_secret(app)
        if not _running_cli():  # CLI commands (migrations, admin tools) must not seed or start jobs
            try:
                seed_defaults()
                FileService.migrate_public_uploads()
            except (OperationalError, ProgrammingError) as exc:  # schema not migrated yet
                db.session.rollback()
                log.warning("bootstrap skipped — database schema missing; run `flask db upgrade` (%s)", str(exc).splitlines()[0][:160])
        _log_boot_summary(app, secret_source="database" if auto_secret else "environment")

    if not _running_cli():
        from app.core.scheduler import start_scheduler

        start_scheduler(app)
    return app


def _running_cli() -> bool:
    """True inside `flask …` commands (Flask sets FLASK_RUN_FROM_CLI), false under gunicorn/tests."""
    import os

    return os.environ.get("FLASK_RUN_FROM_CLI") == "true"


def _log_boot_summary(app: Flask, *, secret_source: str) -> None:
    """One line per process describing the effective configuration and where it came from (no secret values)."""
    import os

    from app.ai import get_ai
    from app.extensions import db
    from config import PLATFORM_MAPPED

    def origin(key: str) -> str:
        return "railway" if key in PLATFORM_MAPPED else ("env" if os.environ.get(key) else "default")

    summary = {
        "env": app.config.get("APP_ENV"), "version": app.config.get("APP_VERSION"),
        "database": f"{db.engine.dialect.name} ({origin('DATABASE_URL')})",
        "secret_key": secret_source, "public_url": f"{app.config.get('PUBLIC_BASE_URL') or '-'} ({origin('PUBLIC_BASE_URL')})",
        "uploads": f"{app.config.get('UPLOAD_FOLDER')} ({origin('UPLOAD_FOLDER')})",
        "ai": [p["name"] for p in get_ai().status()] or "rules-only (set GROQ_API_KEY / GEMINI_API_KEY)",
        "mail": "smtp" if app.config.get("MAIL_SERVER") else "console (set MAIL_SERVER)",
        "metrics": "token-protected" if app.config.get("METRICS_TOKEN") else ("disabled (set METRICS_TOKEN)" if app.config.get("APP_ENV") == "production" else "open (dev)"),
        "auto_mapped": sorted(PLATFORM_MAPPED) or "-",
    }
    log.info("boot: %s", " | ".join(f"{k}={v}" for k, v in summary.items()), extra={"ctx": {"boot": summary}})


def _register_blueprints(app: Flask) -> None:
    from app.routes.admin import admin_bp
    from app.routes.api import api_bp
    from app.routes.auth import auth_bp
    from app.routes.files import files_bp
    from app.routes.main import main_bp
    from app.routes.user import user_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp, url_prefix="/auth")
    app.register_blueprint(user_bp, url_prefix="/user")
    app.register_blueprint(admin_bp, url_prefix="/admin")
    app.register_blueprint(api_bp, url_prefix="/api")
    app.register_blueprint(files_bp)


def _register_template_helpers(app: Flask) -> None:
    from app.models import PRIORITIES, STATUSES
    from app.security.rbac import Perm
    from app.utils.time import format_dt

    tz = app.config.get("APP_TIMEZONE", "UTC")
    app.jinja_env.filters["dt"] = lambda value, fmt="%d %b %Y, %I:%M %p": format_dt(value, tz, fmt)
    app.jinja_env.filters["date"] = lambda value: format_dt(value, tz, "%d %b %Y")

    @app.context_processor
    def inject_globals():
        unread = 0
        try:
            from app.models import Notification

            if current_user.is_authenticated:
                unread = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
        except Exception:
            log.debug("non-fatal lookup failed", exc_info=True)
        portal_mode = bool(current_user.is_authenticated and not current_user.is_staff_member)
        open_tickets = 0
        if portal_mode:
            try:
                from app.models import OPEN_STATUSES, Complaint

                open_tickets = Complaint.query.filter(Complaint.user_id == current_user.id,
                                                      Complaint.status.in_(OPEN_STATUSES)).count()
            except Exception:
                log.debug("open ticket count unavailable", exc_info=True)
        return {"unread_notifications": unread, "Perm": Perm, "STATUSES": STATUSES, "PRIORITIES": PRIORITIES,
                "app_name": app.config.get("APP_NAME", "Smart Complaint"), "portal_mode": portal_mode,
                "open_tickets": open_tickets}


def _register_guards(app: Flask) -> None:
    @app.before_request
    def enforce_password_change():
        if (current_user.is_authenticated and current_user.must_change_password
                and request.endpoint not in _PASSWORD_CHANGE_ALLOWED and not request.path.startswith("/static/")):
            if request.path.startswith("/api/"):
                return {"error": "password_change_required", "message": "Please change your password first."}, 403
            return redirect(url_for("auth.change_password"))
        return None


def _register_cli(app: Flask) -> None:
    import click

    from app.extensions import db

    @app.cli.command("bootstrap")
    def bootstrap():
        """Seed default data and the first super admin (idempotent; run after `db upgrade`)."""
        from app.services.bootstrap_service import seed_defaults

        seed_defaults()
        click.echo("bootstrap complete")

    @app.cli.command("sla-scan")
    def sla_scan():
        """Flag tickets past their SLA deadline and alert the team (run from cron)."""
        from app.services.sla_service import SlaService

        click.echo(f"{SlaService.scan()} ticket(s) flagged")

    def _one_time_password() -> str:
        from app.services.bootstrap_service import _random_password

        return _random_password()

    @app.cli.command("list-admins")
    def list_admins():
        """Show every staff / admin account (never prints passwords)."""
        from app.models import User
        from app.security.rbac import STAFF_ROLES

        rows = User.query.filter(User.role.in_(STAFF_ROLES)).order_by(User.role.desc(), User.email).all()
        if not rows:
            click.echo("No admin or staff accounts exist.")
        for u in rows:
            click.echo(f"{u.role:<12} {u.account_status:<10} {'must-change' if u.must_change_password else 'ok':<12} {u.email}  ({u.full_name})")

    @app.cli.command("create-admin")
    @click.option("--email", required=True)
    @click.option("--name", default="System Administrator")
    @click.option("--role", type=click.Choice(["admin", "super_admin"]), default="super_admin")
    @click.option("--password", envvar="ADMIN_PASSWORD", default=None,
                  help="Defaults to $ADMIN_PASSWORD; if neither is given a one-time password is generated and printed.")
    def create_admin(email, name, role, password):
        """Create an admin account (non-interactive; works in Railway's console)."""
        from app.models import User
        from app.security.passwords import password_problems
        from app.services.settings_service import SettingsService

        email = email.strip().lower()
        if User.query.filter(db.func.lower(User.email) == email).first():
            raise click.ClickException(f"{email} already exists — use `reset-admin-password --email {email}` instead.")
        generated = not password
        password = password or _one_time_password()
        problems = password_problems(password, email)
        if problems:
            raise click.ClickException(" ".join(problems))
        SettingsService.create_staff_account(name, email, password, role, None)
        click.echo(f"Created {role} {email} — must change password at first sign-in.")
        if generated:
            click.echo(f"One-time password: {password}")

    @app.cli.command("reset-admin-password")
    @click.option("--email", required=True)
    def reset_admin_password(email):
        """Recovery: give an admin a new one-time password (printed once) and sign out their sessions."""
        from app.models import User
        from app.security.rbac import STAFF_ROLES
        from app.services.security_service import LoginGuard, audit

        user = User.query.filter(db.func.lower(User.email) == email.strip().lower()).first()
        if user is None or user.role not in STAFF_ROLES:
            raise click.ClickException(f"No admin/staff account with email {email}. Run `list-admins`.")
        password = _one_time_password()
        user.set_password(password)
        user.must_change_password, user.account_status = True, "active"
        user.rotate_session()
        audit(None, "ADMIN_PASSWORD_RESET_CLI", user.email)
        db.session.commit()
        LoginGuard.record(user.email, success=True)   # lift any lockout
        click.echo(f"New one-time password for {user.email}: {password}")
        click.echo("Sign in at /auth/admin/login — you'll be asked to choose a new password.")

    @app.cli.command("purge-security-logs")
    @click.option("--days", default=30, show_default=True)
    def purge_security_logs(days):
        """Delete login-attempt records older than N days."""
        from app.services.security_service import LoginGuard

        click.echo(f"{LoginGuard.purge(days)} record(s) removed")

    @app.cli.command("ai-check")
    def ai_check():
        """Send a tiny request through the AI provider chain and report which provider answered."""
        from app.ai import get_ai

        ai = get_ai()
        click.echo(f"enabled={ai.enabled} providers={ai.status()}")
        result = ai.understand("Hello", stage="idle", draft_summary=None, categories=["General"])
        click.echo(f"result={result}")
