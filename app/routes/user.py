from io import BytesIO

from flask import Blueprint, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from app.extensions import db
from app.forms import ChangePasswordForm, ComplaintForm, EmailChangeForm, ProfileForm, RatingForm, ReopenForm, UserReplyForm
from app.models import (
    CLOSED_STATUSES,
    OPEN_STATUSES,
    PAUSED_STATUSES,
    Complaint,
    ComplaintCategory,
    KnowledgeBaseArticle,
    Notification,
)
from app.security.uploads import UploadRejected
from app.services.account_service import AccountError, AccountService
from app.services.complaint_service import SLA_HOURS, ComplaintService, WorkflowError, department_for
from app.services.settings_service import SettingsService
from app.utils.time import format_dt

user_bp = Blueprint("user", __name__)

# Icon per category for the complaint form tiles (unknown categories get a generic icon).
CATEGORY_ICONS = {
    "Academic": "bi-mortarboard", "Hostel": "bi-house-door", "ICT": "bi-laptop", "Finance": "bi-cash-coin",
    "Security": "bi-shield-exclamation", "Maintenance": "bi-tools", "Administration": "bi-building",
    "Health Services": "bi-heart-pulse",
}
STATUS_TABS = {"all": None, "open": OPEN_STATUSES, "awaiting": tuple(PAUSED_STATUSES), "resolved": tuple(CLOSED_STATUSES)}


def _own_ticket(ticket_id: str) -> Complaint:
    return Complaint.query.filter_by(ticket_id=ticket_id.strip().upper(), user_id=current_user.id).first_or_404()


def _mine():
    return Complaint.query.filter_by(user_id=current_user.id)


@user_bp.route("/dashboard")
@login_required
def dashboard():
    mine = _mine()
    stats = {
        "total": mine.count(),
        "open": mine.filter(Complaint.status.in_(OPEN_STATUSES)).count(),
        "awaiting": mine.filter(Complaint.status.in_(PAUSED_STATUSES)).count(),
        "resolved": mine.filter(Complaint.status.in_(CLOSED_STATUSES)).count(),
    }
    recent = mine.order_by(Complaint.updated_at.desc()).limit(6).all()
    attention = (mine.filter(Complaint.status.in_(PAUSED_STATUSES)).order_by(Complaint.updated_at.desc()).limit(3).all()
                 + mine.filter(Complaint.status.in_(CLOSED_STATUSES), Complaint.satisfaction_rating.is_(None))
                 .order_by(Complaint.resolved_at.desc()).limit(3).all())[:4]
    notes = Notification.query.filter_by(user_id=current_user.id).order_by(Notification.created_at.desc()).limit(5).all()
    return render_template("user/dashboard.html", stats=stats, complaints=recent, attention=attention, notes=notes)


@user_bp.route("/complaints/new", methods=["GET", "POST"])
@login_required
def new_complaint():
    form = ComplaintForm()
    categories = ComplaintCategory.query.filter_by(is_active=True).order_by(ComplaintCategory.name).all()
    form.category.choices = [(c.id, c.name) for c in categories]
    if request.method == "GET" and request.args.get("category", type=int) in dict(form.category.choices):
        form.category.data = request.args.get("category", type=int)
    if form.validate_on_submit():
        try:
            complaint = ComplaintService.create_complaint(
                current_user.id, form.title.data.strip(), form.description.data.strip(), form.category.data,
                form.priority.data, form.attachment.data, location=form.location.data, occurred_on=form.occurred_on.data)
        except UploadRejected as exc:
            form.attachment.errors = [str(exc)]
        else:
            flash(f"Complaint submitted. Your tracking ID is {complaint.ticket_id}.", "success")
            return redirect(url_for("user.track", ticket_id=complaint.ticket_id))
    tiles = [{"id": c.id, "name": c.name, "icon": CATEGORY_ICONS.get(c.name, "bi-tag"),
              "department": department_for(c.name), "description": c.description or ""} for c in categories]
    return render_template("user/new_complaint.html", form=form, tiles=tiles, sla_hours=SLA_HOURS,
                           max_mb=current_app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024))


@user_bp.route("/complaints")
@login_required
def complaints():
    tab = request.args.get("tab", "all")
    tab = tab if tab in STATUS_TABS else "all"
    term = request.args.get("q", "").strip()[:100]
    query = _mine()
    if STATUS_TABS[tab]:
        query = query.filter(Complaint.status.in_(STATUS_TABS[tab]))
    if term:
        like = f"%{term}%"
        query = query.filter(db.or_(Complaint.ticket_id.ilike(like), Complaint.title.ilike(like)))
    pagination = query.order_by(Complaint.created_at.desc()).paginate(page=request.args.get("page", 1, type=int), per_page=10, error_out=False)
    counts = {name: (_mine().filter(Complaint.status.in_(statuses)).count() if statuses else _mine().count())
              for name, statuses in STATUS_TABS.items()}
    return render_template("user/complaints.html", pagination=pagination, tab=tab, term=term, counts=counts)


@user_bp.get("/track")
@login_required
def track_lookup():
    ticket = request.args.get("ticket", "").strip().upper()
    if ticket and _mine().filter_by(ticket_id=ticket).first():
        return redirect(url_for("user.track", ticket_id=ticket))
    flash("We couldn't find that ticket ID on your account." if ticket else "Enter a ticket ID to track.", "warning")
    return redirect(request.referrer or url_for("user.complaints"))


@user_bp.route("/track/<ticket_id>", methods=["GET", "POST"])
@login_required
def track(ticket_id):
    complaint = _own_ticket(ticket_id)
    form = UserReplyForm()
    if form.validate_on_submit():
        if complaint.status in CLOSED_STATUSES:
            flash("This ticket is closed. Reopen it below if the problem isn't fixed.", "warning")
        else:
            try:
                ComplaintService.add_user_reply(complaint.id, current_user.id, form.message.data, form.attachment.data)
                flash("Your reply has been added to the ticket.", "success")
            except UploadRejected as exc:
                flash(str(exc), "danger")
        return redirect(url_for("user.track", ticket_id=complaint.ticket_id))
    return render_template("user/track.html", complaint=complaint, form=form, rating_form=RatingForm(),
                           reopen_form=ReopenForm(), can_reopen=ComplaintService.can_reopen(complaint))


@user_bp.post("/track/<ticket_id>/rate")
@login_required
def rate(ticket_id):
    complaint, form = _own_ticket(ticket_id), RatingForm()
    if form.validate_on_submit():
        try:
            ComplaintService.rate(complaint, current_user, form.rating.data, form.comment.data)
            flash("Thank you for your feedback!", "success")
        except WorkflowError as exc:
            flash(str(exc), "danger")
    else:
        flash("Please choose a rating from 1 to 5.", "danger")
    return redirect(url_for("user.track", ticket_id=complaint.ticket_id))


@user_bp.post("/track/<ticket_id>/reopen")
@login_required
def reopen(ticket_id):
    complaint, form = _own_ticket(ticket_id), ReopenForm()
    if form.validate_on_submit():
        try:
            ComplaintService.reopen(complaint, current_user, form.reason.data)
            flash("Ticket reopened — the team has been notified.", "success")
        except WorkflowError as exc:
            flash(str(exc), "danger")
    else:
        flash("Please tell us briefly what still isn't fixed.", "danger")
    return redirect(url_for("user.track", ticket_id=complaint.ticket_id))


# ── profile & account ───────────────────────────────────────────────────────

def _profile_context(**forms):
    user = current_user
    mine = _mine()
    rated = [c.satisfaction_rating for c in mine.filter(Complaint.satisfaction_rating.isnot(None))]
    stats = {"total": mine.count(), "open": mine.filter(Complaint.status.in_(OPEN_STATUSES)).count(),
             "resolved": mine.filter(Complaint.status.in_(CLOSED_STATUSES)).count(),
             "avg_rating": round(sum(rated) / len(rated), 1) if rated else None}
    context = {"profile_form": ProfileForm(obj=user, prefix="profile"), "email_form": EmailChangeForm(prefix="email"),
               "password_form": ChangePasswordForm(prefix="password"), "stats": stats,
               "support_email": SettingsService.get("support_email"), "support_phone": SettingsService.get("support_phone")}
    if context["profile_form"].department.data == "General":
        context["profile_form"].department.data = ""
    context.update(forms)
    return context


@user_bp.route("/profile")
@login_required
def profile():
    return render_template("user/profile.html", **_profile_context())


@user_bp.post("/profile")
@login_required
def update_profile():
    form = ProfileForm(prefix="profile")
    if form.validate_on_submit():
        AccountService.update_profile(current_user, full_name=form.full_name.data, phone=form.phone.data,
                                      identifier=form.identifier.data, department=form.department.data,
                                      email_notifications=form.email_notifications.data)
        flash("Profile updated.", "success")
        return redirect(url_for("user.profile"))
    return render_template("user/profile.html", **_profile_context(profile_form=form)), 400


@user_bp.post("/profile/email")
@login_required
def update_email():
    form = EmailChangeForm(prefix="email")
    if form.validate_on_submit():
        try:
            AccountService.change_email(current_user, form.new_email.data, form.password.data)
            flash("Email address updated. Use it the next time you sign in.", "success")
            return redirect(url_for("user.profile") + "#account")
        except AccountError as exc:
            form.password.errors = [str(exc)]
    return render_template("user/profile.html", active_tab="account", **_profile_context(email_form=form)), 400


@user_bp.post("/profile/password")
@login_required
def update_password():
    form = ChangePasswordForm(prefix="password")
    form._email_hint = current_user.email
    if form.validate_on_submit():
        try:
            AccountService.change_password(current_user._get_current_object(), form.current_password.data, form.new_password.data)
            flash("Password changed. Other devices have been signed out.", "success")
            return redirect(url_for("user.profile") + "#security")
        except AccountError as exc:
            form.current_password.errors = [str(exc)]
    return render_template("user/profile.html", active_tab="security", **_profile_context(password_form=form)), 400


@user_bp.post("/profile/sessions/revoke")
@login_required
def revoke_sessions():
    AccountService.sign_out_everywhere(current_user._get_current_object())
    flash("Signed out of all other devices.", "success")
    return redirect(url_for("user.profile") + "#security")


# ── notifications & help ────────────────────────────────────────────────────

@user_bp.route("/notifications")
@login_required
def notifications():
    items = Notification.query.filter_by(user_id=current_user.id).order_by(Notification.created_at.desc()).limit(60).all()
    return render_template("user/notifications.html", notifications=items, unread_count=sum(1 for n in items if not n.is_read))


@user_bp.post("/notifications/read")
@login_required
def mark_notifications_read():
    SettingsService.mark_notifications_read(current_user.id)
    flash("All notifications marked as read.", "success")
    return redirect(url_for("user.notifications"))


@user_bp.get("/notifications/<int:notification_id>")
@login_required
def open_notification(notification_id: int):
    note = Notification.query.filter_by(id=notification_id, user_id=current_user.id).first_or_404()
    if not note.is_read:
        note.is_read = True
        db.session.commit()
    target = note.link if note.link and note.link.startswith("/") and not note.link.startswith("//") else url_for("user.notifications")
    return redirect(target)


@user_bp.route("/faq")
@login_required
def faq():
    articles = KnowledgeBaseArticle.query.filter_by(is_active=True).order_by(KnowledgeBaseArticle.title).all()
    return render_template("user/faq.html", articles=articles)


# ── printable slips ─────────────────────────────────────────────────────────

@user_bp.route("/track/<ticket_id>/print")
@login_required
def print_ticket(ticket_id):
    return render_template("user/print_ticket.html", complaint=_own_ticket(ticket_id))


@user_bp.route("/track/<ticket_id>/pdf")
@login_required
def ticket_pdf(ticket_id):
    complaint = _own_ticket(ticket_id)
    tz = current_app.config.get("APP_TIMEZONE", "UTC")
    stream = BytesIO()
    pdf = canvas.Canvas(stream, pagesize=A4)
    _, height = A4
    y = height - 60
    pdf.setTitle(f"{complaint.ticket_id} slip")
    pdf.setFont("Helvetica-Bold", 16)
    pdf.drawString(50, y, "Complaint Ticket Slip")
    y -= 35
    rows = [
        ("Ticket ID", complaint.ticket_id), ("Name", current_user.full_name), ("Title", complaint.title),
        ("Category", complaint.category.name if complaint.category else ""), ("Department", complaint.department),
        ("Location", complaint.location or "—"), ("Date occurred", complaint.occurred_on.strftime("%d %b %Y") if complaint.occurred_on else "—"),
        ("Priority", complaint.priority), ("Status", complaint.status),
        ("Submitted", format_dt(complaint.created_at, tz)), ("SLA Due", format_dt(complaint.sla_due_at, tz)),
    ]
    for label, value in rows:
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(50, y, f"{label}:")
        pdf.setFont("Helvetica", 10)
        pdf.drawString(150, y, str(value)[:85])
        y -= 22
    y -= 10
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(50, y, "Description:")
    y -= 18
    pdf.setFont("Helvetica", 10)
    for chunk in [complaint.description[i:i + 90] for i in range(0, len(complaint.description), 90)][:30]:
        if y < 50:
            pdf.showPage()
            pdf.setFont("Helvetica", 10)
            y = height - 50
        pdf.drawString(50, y, chunk)
        y -= 15
    pdf.save()
    stream.seek(0)
    return send_file(stream, mimetype="application/pdf", as_attachment=True, download_name=f"{complaint.ticket_id}_slip.pdf")
