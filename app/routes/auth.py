from __future__ import annotations

from datetime import timedelta

from flask import Blueprint, current_app, flash, redirect, render_template, session, url_for
from flask_login import current_user, login_required, login_user, logout_user

from app.extensions import db
from app.forms import ChangePasswordForm, ForgotPasswordForm, LoginForm, RegisterForm, ResetPasswordForm
from app.models import PasswordResetToken, User
from app.security import tokens
from app.services.notification_service import NotificationService
from app.services.security_service import LoginGuard, audit
from app.utils.time import utcnow

auth_bp = Blueprint("auth", __name__)
GENERIC_LOGIN_ERROR = "Invalid email or password."


def _home_for(user) -> str:
    return url_for("admin.dashboard" if user.is_staff_member else "user.dashboard")


def _start_session(user: User) -> None:
    session.pop("agent_memory", None)  # never carry an agent draft across accounts
    session.permanent = True
    login_user(user)
    user.last_login_at = utcnow()
    db.session.commit()


def _attempt_login(form: LoginForm, *, staff_portal: bool):
    """Shared sign-in flow with lockout. Returns a redirect on success, ``None`` otherwise."""
    from app.core import metrics

    portal = "staff" if staff_portal else "user"
    email = form.email.data.lower().strip()
    wait = LoginGuard.retry_after_minutes(email)
    if wait:
        metrics.LOGIN_ATTEMPTS.labels(portal, "locked").inc()
        flash(f"Too many failed attempts. Try again in {wait} minute{'s' if wait != 1 else ''}.", "danger")
        return None
    user = User.query.filter_by(email=email).first()
    valid = bool(user and user.check_password(form.password.data))
    if valid and staff_portal and not user.is_staff_member:
        valid = False
    LoginGuard.record(email, success=valid and user.is_active)
    metrics.LOGIN_ATTEMPTS.labels(portal, "success" if valid and user.is_active else "inactive" if valid else "failure").inc()
    if not valid:
        flash("Invalid administrator credentials." if staff_portal else GENERIC_LOGIN_ERROR, "danger")
        return None
    if not user.is_active:
        flash("This account is not active. Please contact the system administrator.", "danger")
        return None
    _start_session(user)
    audit(user.id, "LOGIN", "staff portal" if staff_portal else "user portal")
    db.session.commit()
    if user.must_change_password:
        flash("Please choose a new password to continue.", "warning")
        return redirect(url_for("auth.change_password"))
    return redirect(_home_for(user))


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(_home_for(current_user))
    form = RegisterForm()
    if form.validate_on_submit():
        email = form.email.data.lower().strip()
        if User.query.filter_by(email=email).first():
            flash("An account with that email already exists. Try signing in or resetting your password.", "danger")
            return render_template("auth/register.html", form=form)
        user = User(full_name=form.full_name.data.strip(), email=email)
        user.set_password(form.password.data)
        db.session.add(user)
        db.session.commit()
        flash("Account created successfully. Please sign in.", "success")
        return redirect(url_for("auth.login"))
    return render_template("auth/register.html", form=form)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(_home_for(current_user))
    form = LoginForm()
    if form.validate_on_submit():
        response = _attempt_login(form, staff_portal=False)
        if response:
            return response
    return render_template("auth/login.html", form=form)


@auth_bp.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if current_user.is_authenticated:
        return redirect(_home_for(current_user))
    form = LoginForm()
    if form.validate_on_submit():
        response = _attempt_login(form, staff_portal=True)
        if response:
            return response
    return render_template("auth/admin_login.html", form=form)


@auth_bp.route("/logout")
def logout():
    was_staff = current_user.is_authenticated and current_user.is_staff_member
    if current_user.is_authenticated:
        audit(current_user.id, "LOGOUT")
        db.session.commit()
    logout_user()
    session.pop("agent_memory", None)
    flash("You have signed out.", "info")
    return redirect(url_for("admin.landing" if was_staff else "main.index"))


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    """Email a one-time reset link. The response never reveals whether the account exists."""
    if current_user.is_authenticated:
        return redirect(_home_for(current_user))
    form = ForgotPasswordForm()
    if form.validate_on_submit():
        email = form.email.data.lower().strip()
        if LoginGuard.retry_after_minutes(email, kind="reset"):
            flash("Too many reset requests from this network. Please try again later.", "danger")
            return render_template("auth/forgot_password.html", form=form)
        LoginGuard.record(email, success=True, kind="reset")
        user = User.query.filter_by(email=email).first()
        if user and user.is_active:
            PasswordResetToken.query.filter_by(user_id=user.id, is_used=False).update({"is_used": True})
            raw, digest = tokens.new_token()
            ttl = current_app.config["PASSWORD_RESET_TTL_MINUTES"]
            db.session.add(PasswordResetToken(user_id=user.id, token=digest, expires_at=utcnow() + timedelta(minutes=ttl)))
            link = url_for("auth.reset_password", token=raw, _external=True)
            NotificationService.notify(
                user, "Password reset requested", "A password reset was requested for your account.", email=False)
            db.session.info.setdefault("pending_mail", []).append((
                user.email, "Reset your password",
                f"Hello {user.full_name.split()[0]},\n\nUse this link within {ttl} minutes to choose a new password:\n{link}\n\n"
                "If you didn't ask for this, you can ignore this email — your password won't change.",
            ))
            audit(user.id, "PASSWORD_RESET_REQUESTED")
            db.session.commit()
        flash("If an account exists for that email, we've sent a reset link. Check your inbox (and spam folder).", "info")
        return redirect(url_for("auth.login"))
    return render_template("auth/forgot_password.html", form=form)


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    record = PasswordResetToken.query.filter_by(token=tokens.digest(token), is_used=False).first()
    if record is None or record.is_expired or not record.user.is_active:
        flash("This password reset link is invalid or has expired. Please request a new one.", "danger")
        return redirect(url_for("auth.forgot_password"))
    form = ResetPasswordForm()
    form._email_hint = record.user.email
    if form.validate_on_submit():
        user = record.user
        user.set_password(form.password.data)
        user.must_change_password = False
        user.rotate_session()  # sign out every existing session
        PasswordResetToken.query.filter_by(user_id=user.id, is_used=False).update({"is_used": True})
        LoginGuard.record(user.email, success=True)  # clear the lockout counter
        audit(user.id, "PASSWORD_RESET_COMPLETED")
        db.session.commit()
        flash("Password reset successfully. You can now sign in.", "success")
        return redirect(url_for("auth.login"))
    return render_template("auth/reset_password.html", form=form)


@auth_bp.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    form = ChangePasswordForm()
    form._email_hint = current_user.email
    if form.validate_on_submit():
        from app.services.account_service import AccountError, AccountService

        user = current_user._get_current_object()
        try:
            AccountService.change_password(user, form.current_password.data, form.new_password.data)
            flash("Password changed successfully. Other devices have been signed out.", "success")
            return redirect(_home_for(user))
        except AccountError as exc:
            flash(str(exc), "danger")
    return render_template("auth/change_password.html", form=form)
