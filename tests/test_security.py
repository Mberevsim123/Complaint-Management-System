"""Security regression tests for the critical findings."""
from datetime import timedelta

from app.extensions import db
from tests.conftest import PASSWORD, PNG, login, make_complaint, make_user, upload

# ── 1. password reset never reveals the link ─────────────────────────────────

def test_forgot_password_does_not_display_link_and_emails_it(app, mailbox):
    from app.models import PasswordResetToken

    user = make_user("victim@example.com")
    client = app.test_client()
    page = client.post("/auth/forgot-password", data={"email": "victim@example.com"}, follow_redirects=True)
    assert b"reset-password/" not in page.data
    assert b"If an account exists" in page.data
    assert len(mailbox) == 1 and "reset-password/" in mailbox[0][2]
    raw = mailbox[0][2].split("reset-password/")[1].split()[0]
    stored = PasswordResetToken.query.filter_by(user_id=user.id).one()
    assert stored.token != raw and len(stored.token) == 64  # only the digest is stored

    response = client.post(f"/auth/reset-password/{raw}", data={"password": "Brand-new-2026", "confirm_password": "Brand-new-2026"})
    assert response.status_code == 302
    db.session.refresh(user)
    assert user.check_password("Brand-new-2026")
    again = client.get(f"/auth/reset-password/{raw}", follow_redirects=True)  # one-time use
    assert b"invalid or has expired" in again.data


def test_forgot_password_is_identical_for_unknown_email(app, mailbox):
    page = app.test_client().post("/auth/forgot-password", data={"email": "nobody@example.com"}, follow_redirects=True)
    assert b"If an account exists" in page.data and mailbox == []


def test_reset_requests_are_throttled(app, mailbox):
    make_user("spam@example.com")
    client = app.test_client()
    for _ in range(app.config["RESET_REQUESTS_PER_WINDOW"]):
        client.post("/auth/forgot-password", data={"email": "spam@example.com"})
    blocked = client.post("/auth/forgot-password", data={"email": "spam@example.com"}, follow_redirects=True)
    assert b"Too many reset requests" in blocked.data


# ── 2. no usable default credentials ─────────────────────────────────────────

def test_bootstrap_admin_is_super_admin_and_must_change_password(app):
    from app.models import User

    admin = User.query.filter_by(email="admin@example.com").one()
    assert admin.role == "super_admin" and admin.must_change_password
    client = app.test_client()
    first = login(client, "admin@example.com", "Admin@12345", staff=True)
    assert first.headers["Location"].endswith("/auth/change-password")
    assert client.get("/admin/dashboard").headers["Location"].endswith("/auth/change-password")
    client.post("/auth/change-password", data={"current_password": "Admin@12345", "new_password": "Fresh-root-2026",
                                               "confirm_password": "Fresh-root-2026"})
    assert client.get("/admin/dashboard").status_code == 200


def test_legacy_published_password_forces_change(app):
    from app.models import User
    from app.services.bootstrap_service import seed_defaults

    legacy = make_user("old-admin@example.com", role="admin", password="Admin@123")
    seed_defaults()
    assert db.session.get(User, legacy.id).must_change_password


# ── 3. attachments are private ───────────────────────────────────────────────

def test_attachments_stored_privately_and_authorised(app):
    owner, stranger = make_user("owner@example.com"), make_user("stranger@example.com")
    staff_other = make_user("ict@example.com", role="staff", department="ICT Department")
    complaint = make_complaint(owner, attachment=upload())
    attachment = complaint.attachments[0]
    assert "static" not in app.config["UPLOAD_FOLDER"] and not attachment.file_path.startswith("uploads/")

    def fetch(email, staff=False):
        client = app.test_client()
        login(client, email, staff=staff)
        response = client.get(f"/files/{attachment.id}")
        status, body, headers = response.status_code, response.get_data(), dict(response.headers)
        response.close()  # release the streamed file handle
        return status, body, headers

    status, body, headers = fetch("owner@example.com")
    assert status == 200 and body == PNG and headers["X-Content-Type-Options"] == "nosniff"
    assert fetch("stranger@example.com")[0] == 404
    assert fetch("ict@example.com", staff=True)[0] == 404       # other department
    assert app.test_client().get(f"/files/{attachment.id}").status_code in (302, 401)
    assert stranger and staff_other


def test_upload_content_must_match_extension(app):
    from app.security.uploads import UploadRejected

    owner = make_user("faker@example.com")
    for data, name in [(b"<html><script>alert(1)</script>", "image.png"), (b"MZ\x90\x00", "doc.pdf"), (PNG, "shell.php")]:
        try:
            make_complaint(owner, attachment=upload(data, name))
            raise AssertionError(f"{name} should have been rejected")
        except UploadRejected:
            pass
    from app.models import Complaint

    assert Complaint.query.filter_by(user_id=owner.id).count() == 0  # all-or-nothing


# ── 4. brute-force protection ────────────────────────────────────────────────

def test_account_locks_after_repeated_failures(app):
    make_user("target@example.com")
    client = app.test_client()
    for _ in range(app.config["LOGIN_MAX_FAILURES"]):
        login(client, "target@example.com", "wrong-password-1")
    locked = client.post("/auth/login", data={"email": "target@example.com", "password": PASSWORD}, follow_redirects=True)
    assert b"Too many failed attempts" in locked.data
    with client.session_transaction() as sess:
        assert "_user_id" not in sess


def test_lock_expires_after_window(app):
    from app.models import LoginAttempt

    make_user("later@example.com")
    client = app.test_client()
    for _ in range(app.config["LOGIN_MAX_FAILURES"]):
        login(client, "later@example.com", "wrong-password-1")
    LoginAttempt.query.update({"created_at": LoginAttempt.created_at - timedelta(minutes=app.config["LOGIN_WINDOW_MINUTES"] + 1)})
    db.session.commit()
    assert login(client, "later@example.com").status_code == 302


# ── 5. RBAC ──────────────────────────────────────────────────────────────────

def test_staff_only_see_their_department(app):
    owner = make_user("c@example.com")
    hostel = make_complaint(owner, "The hostel room tap is broken and water is leaking everywhere")
    ict = make_complaint(owner, "I cannot login to the student portal, it says my password is wrong")
    make_user("hostel.staff@example.com", role="staff", department="Hostel Management")
    client = app.test_client()
    login(client, "hostel.staff@example.com", staff=True)
    listing = client.get("/admin/complaints").data
    assert hostel.ticket_id.encode() in listing and ict.ticket_id.encode() not in listing
    assert client.get(f"/admin/complaints/{ict.id}").status_code == 404
    assert client.get("/admin/users").status_code == 403
    assert client.get("/admin/settings").status_code == 403
    assert client.get("/admin/complaints/export").status_code == 403


def test_admin_cannot_create_super_admin_but_super_admin_can(app):
    from app.models import User

    make_user("ops@example.com", role="admin")
    client = app.test_client()
    login(client, "ops@example.com", staff=True)
    form = {"staff-full_name": "Sneaky Person", "staff-email": "sneaky@example.com", "staff-role": "super_admin",
            "staff-department_id": "0", "staff-password": "Very-strong-2026", "staff-confirm_password": "Very-strong-2026",
            "staff-submit": "1"}
    client.post("/admin/settings", data=form)
    assert User.query.filter_by(email="sneaky@example.com").first() is None
    form["staff-role"], form["staff-email"] = "staff", "agent@example.com"
    form["staff-department_id"] = "1"
    client.post("/admin/settings", data=form)
    created = User.query.filter_by(email="agent@example.com").one()
    assert created.role == "staff" and created.must_change_password


def test_last_super_admin_cannot_be_removed(app):
    from app.models import User
    from app.services.settings_service import SettingsService

    root = User.query.filter_by(role="super_admin").one()
    other = make_user("second@example.com", role="admin")
    assert SettingsService.remove_staff_account(root.id, other.id) is False
    assert SettingsService.remove_staff_account(other.id, root.id) is True
    assert db.session.get(User, other.id).is_deleted


# ── sessions & headers ───────────────────────────────────────────────────────

def test_password_change_signs_out_other_sessions(app):
    make_user("multi@example.com")
    laptop, phone = app.test_client(), app.test_client()
    login(laptop, "multi@example.com")
    login(phone, "multi@example.com")
    laptop.post("/auth/change-password", data={"current_password": PASSWORD, "new_password": "Another-pass-2026",
                                               "confirm_password": "Another-pass-2026"})
    assert laptop.get("/user/dashboard").status_code == 200
    assert phone.get("/user/dashboard").status_code == 302  # kicked out


def test_suspension_ends_active_sessions(app):
    from app.models import User
    from app.services.settings_service import SettingsService

    user = make_user("bad@example.com")
    client = app.test_client()
    login(client, "bad@example.com")
    SettingsService.suspend_user(user.id, User.query.filter_by(role="super_admin").one().id)
    assert client.get("/user/dashboard").status_code == 302


def test_weak_passwords_rejected(app):
    page = app.test_client().post("/auth/register", data={"full_name": "Weak Person", "email": "weak@example.com",
                                                          "password": "password", "confirm_password": "password"})
    assert b"letters and numbers" in page.data or b"too common" in page.data


def test_security_headers_and_health(app):
    client = app.test_client()
    response = client.get("/")
    for header in ("Content-Security-Policy", "X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy", "X-Request-ID"):
        assert header in response.headers
    assert "'unsafe-inline'" not in response.headers["Content-Security-Policy"].split("script-src")[1].split(";")[0]
    assert client.get("/healthz").get_json() == {"status": "ok"}
    ready = client.get("/readyz").get_json()
    assert ready["database"] == "ok" and ready["ai"]["enabled"] is False


def test_csv_export_neutralises_formulas(app):
    owner = make_user("csv@example.com")
    make_complaint(owner, "=HYPERLINK(\"http://evil\") my hostel water is not running", title="=cmd|' /C calc'!A0")
    admin = make_user("exporter@example.com", role="admin")
    client = app.test_client()
    login(client, admin.email, staff=True)
    body = client.get("/admin/complaints/export").get_data(as_text=True)
    assert "'=cmd" in body and "\n=cmd" not in body
