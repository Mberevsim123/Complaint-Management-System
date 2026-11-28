"""Staff & admin portal. Every route declares the permission it needs (see app/security/rbac.py)."""
from __future__ import annotations

import csv
import secrets
import string
from io import BytesIO, StringIO

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, send_file, stream_with_context, url_for
from flask_login import current_user
from openpyxl import Workbook
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from app.extensions import db
from app.forms import (
    CategoryForm,
    CleanupForm,
    DepartmentForm,
    KnowledgeBaseForm,
    MergeForm,
    ResponseForm,
    StaffAccountForm,
    SystemInfoForm,
)
from app.models import (
    OPEN_STATUSES,
    PRIORITIES,
    STATUSES,
    AuditLog,
    Complaint,
    ComplaintCategory,
    Department,
    KnowledgeBaseArticle,
    Notification,
    User,
)
from app.security.rbac import (
    STAFF_ROLES,
    Perm,
    assignable_roles,
    can_access_complaint,
    can_manage_account,
    has_permission,
    permission_required,
    scope_complaints,
    staff_required,
)
from app.services.analytics_service import AnalyticsService
from app.services.complaint_service import ComplaintService, WorkflowError
from app.services.search_service import SearchService
from app.services.security_service import audit
from app.services.settings_service import SettingsService
from app.utils.time import utcnow

admin_bp = Blueprint("admin", __name__)
EXPORT_COLUMNS = ["Ticket ID", "Title", "Category", "Department", "Assignee", "Priority", "Status", "Sentiment",
                  "Created (UTC)", "SLA Due (UTC)", "Resolved (UTC)", "CSAT"]


def _safe_cell(value) -> str:
    """Neutralise spreadsheet formula injection (=, +, -, @ at the start of a cell)."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _export_row(c: Complaint) -> list[str]:
    return [_safe_cell(v) for v in (c.ticket_id, c.title, c.category.name if c.category else "", c.department,
                                    c.assignee.full_name if c.assignee else "", c.priority, c.status, c.sentiment,
                                    c.created_at, c.sla_due_at, c.resolved_at, c.satisfaction_rating)]


def _scoped():
    return scope_complaints(Complaint.query, current_user)


def _accessible_complaint_or_404(complaint_id: int) -> Complaint:
    complaint = db.get_or_404(Complaint, complaint_id)
    if not can_access_complaint(current_user, complaint):
        abort(404)
    return complaint


# ── entry ────────────────────────────────────────────────────────────────────

@admin_bp.route("/")
def landing():
    return render_template("admin/landing.html")


@admin_bp.route("/login")
def login():
    return redirect(url_for("auth.admin_login"))


@admin_bp.route("/dashboard")
@staff_required
def dashboard():
    complaints = _scoped().order_by(Complaint.created_at.desc()).limit(8).all()
    my_queue = (_scoped().filter(Complaint.assignee_id == current_user.id, Complaint.status.in_(OPEN_STATUSES))
                .order_by(Complaint.sla_due_at.asc()).limit(6).all())
    return render_template("admin/dashboard.html", stats=AnalyticsService.overview(current_user), complaints=complaints,
                           my_queue=my_queue, performance=AnalyticsService.department_performance(current_user)[:6],
                           emerging=AnalyticsService.emerging_issues(current_user))


@admin_bp.route("/search")
@staff_required
def search():
    return render_template("admin/search.html", results=SearchService.search(request.args.get("q", ""), current_user))


@admin_bp.route("/reports")
@permission_required(Perm.REPORTS_VIEW)
def reports():
    days = request.args.get("days", 90, type=int)
    days = days if days in (7, 30, 90, 180, 365) else 90
    return render_template("admin/reports.html", days=days, stats=AnalyticsService.overview(current_user),
                           levels=AnalyticsService.service_levels(current_user, days),
                           performance=AnalyticsService.department_performance(current_user, days),
                           emerging=AnalyticsService.emerging_issues(current_user))


# ── complaints ───────────────────────────────────────────────────────────────

@admin_bp.route("/complaints")
@staff_required
def complaints():
    args = request.args
    query = _scoped()
    filters = {k: args.get(k, "") for k in ("status", "priority", "department", "q", "queue")}
    if filters["status"] in STATUSES:
        query = query.filter(Complaint.status == filters["status"])
    elif filters["status"] == "open":
        query = query.filter(Complaint.status.in_(OPEN_STATUSES))
    if filters["priority"] in PRIORITIES:
        query = query.filter(Complaint.priority == filters["priority"])
    if filters["department"].isdigit():
        query = query.filter(Complaint.department_id == int(filters["department"]))
    if filters["queue"] == "mine":
        query = query.filter(Complaint.assignee_id == current_user.id)
    elif filters["queue"] == "unassigned":
        query = query.filter(Complaint.assignee_id.is_(None), Complaint.status.in_(OPEN_STATUSES))
    elif filters["queue"] == "overdue":
        query = query.filter(Complaint.status.in_(OPEN_STATUSES), Complaint.sla_paused_at.is_(None), Complaint.sla_due_at < utcnow())
    if filters["q"]:
        like = f"%{filters['q'][:100]}%"
        query = query.filter(db.or_(Complaint.ticket_id.ilike(like), Complaint.title.ilike(like)))
    pagination = query.order_by(Complaint.created_at.desc()).paginate(page=args.get("page", 1, type=int), per_page=15, error_out=False)
    departments = Department.query.filter_by(is_active=True).order_by(Department.name).all()
    return render_template("admin/complaints.html", pagination=pagination, filters=filters, departments=departments,
                           can_bulk=has_permission(current_user, Perm.COMPLAINTS_BULK))


@admin_bp.post("/complaints/bulk")
@permission_required(Perm.COMPLAINTS_BULK)
def bulk_complaints():
    action, value = request.form.get("action", ""), request.form.get("value") or None
    try:
        count = ComplaintService.bulk(_scoped(), request.form.getlist("ids"), current_user, action, value)
        flash(f"Updated {count} ticket(s).", "success" if count else "warning")
    except WorkflowError as exc:
        flash(str(exc), "danger")
    return redirect(request.referrer or url_for("admin.complaints"))


def _assignee_choices(complaint: Complaint) -> list[tuple[int, str]]:
    staff = User.query.filter(User.role.in_(STAFF_ROLES), User.account_status == "active")
    if not has_permission(current_user, Perm.COMPLAINTS_ASSIGN):
        staff = staff.filter(User.id == current_user.id)
    elif complaint.department_id:
        staff = staff.filter(db.or_(User.department_id == complaint.department_id, User.role.in_(["admin", "super_admin"])))
    choices = [(0, "Unassigned")] + [(u.id, f"{u.full_name} · {u.role_label}") for u in staff.order_by(User.full_name)]
    if complaint.assignee and complaint.assignee_id not in {c[0] for c in choices}:
        choices.append((complaint.assignee_id, f"{complaint.assignee.full_name} · {complaint.assignee.role_label}"))
    return choices


@admin_bp.route("/complaints/<int:complaint_id>", methods=["GET", "POST"])
@staff_required
def complaint_detail(complaint_id):
    complaint = _accessible_complaint_or_404(complaint_id)
    form = ResponseForm(status=complaint.status, department_id=complaint.department_id or 0,
                        assignee_id=complaint.assignee_id or 0, category_id=complaint.category_id)
    form.department_id.choices = [(0, "— keep —")] + [(d.id, d.name) for d in Department.query.filter_by(is_active=True).order_by(Department.name)]
    form.category_id.choices = [(c.id, c.name) for c in ComplaintCategory.query.filter_by(is_active=True).order_by(ComplaintCategory.name)]
    form.assignee_id.choices = _assignee_choices(complaint)
    if form.validate_on_submit():
        if not form.internal.data and not (form.message.data or "").strip() and form.status.data == complaint.status \
                and form.assignee_id.data == (complaint.assignee_id or 0) and form.category_id.data == complaint.category_id \
                and form.department_id.data in (0, complaint.department_id):
            flash("Nothing to update — change a field or write a reply.", "info")
            return redirect(url_for("admin.complaint_detail", complaint_id=complaint.id))
        can_route = has_permission(current_user, Perm.COMPLAINTS_ASSIGN)
        try:
            ComplaintService.update(
                complaint.id, current_user, status=form.status.data, message=form.message.data or "",
                department_id=(form.department_id.data or None) if can_route else None,
                assignee_id=form.assignee_id.data if form.assignee_id.data in dict(form.assignee_id.choices) else None,
                category_id=form.category_id.data if has_permission(current_user, Perm.COMPLAINTS_RECLASSIFY) else None,
                internal=bool(form.internal.data),
            )
            flash("Internal note saved." if form.internal.data else "Ticket updated.", "success")
        except WorkflowError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("admin.complaint_detail", complaint_id=complaint.id))
    return render_template("admin/complaint_detail.html", complaint=complaint, form=form, merge_form=MergeForm(),
                           can_merge=has_permission(current_user, Perm.COMPLAINTS_MERGE))


@admin_bp.post("/complaints/<int:complaint_id>/merge")
@permission_required(Perm.COMPLAINTS_MERGE)
def merge_complaint(complaint_id):
    source, form = _accessible_complaint_or_404(complaint_id), MergeForm()
    if form.validate_on_submit():
        target = _scoped().filter(Complaint.ticket_id == form.target_ticket.data.strip().upper()).first()
        if target is None:
            flash("Target ticket not found.", "danger")
        else:
            try:
                ComplaintService.merge(source, target, current_user)
                flash(f"{source.ticket_id} merged into {target.ticket_id}.", "success")
                return redirect(url_for("admin.complaint_detail", complaint_id=target.id))
            except WorkflowError as exc:
                flash(str(exc), "danger")
    return redirect(url_for("admin.complaint_detail", complaint_id=complaint_id))


# ── exports (streamed so memory stays flat regardless of volume) ─────────────

@admin_bp.route("/complaints/export")
@permission_required(Perm.EXPORTS_RUN)
def export_complaints():
    audit(current_user.id, "COMPLAINTS_EXPORTED", "CSV export")
    db.session.commit()
    query = _scoped().order_by(Complaint.created_at.desc())

    def generate():
        buffer = StringIO()
        writer = csv.writer(buffer)
        writer.writerow(EXPORT_COLUMNS)
        yield "﻿" + buffer.getvalue()
        for complaint in query.yield_per(500):
            buffer.seek(0)
            buffer.truncate()
            writer.writerow(_export_row(complaint))
            yield buffer.getvalue()

    return Response(stream_with_context(generate()), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=complaints_report.csv"})


@admin_bp.route("/complaints/export-excel")
@permission_required(Perm.EXPORTS_RUN)
def export_complaints_excel():
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Complaints")
    ws.append(EXPORT_COLUMNS)
    for complaint in _scoped().order_by(Complaint.created_at.desc()).yield_per(500):
        ws.append(_export_row(complaint))
    stream = BytesIO()
    wb.save(stream)
    stream.seek(0)
    audit(current_user.id, "COMPLAINTS_EXPORTED", "Excel export")
    db.session.commit()
    return send_file(stream, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name="complaints_report.xlsx")


@admin_bp.route("/complaints/export-pdf")
@permission_required(Perm.EXPORTS_RUN)
def export_complaints_pdf():
    stream = BytesIO()
    pdf = canvas.Canvas(stream, pagesize=A4)
    _, height = A4
    y = height - 50
    pdf.setFont("Helvetica-Bold", 15)
    pdf.drawString(40, y, "Complaint Management Report")
    y -= 28
    pdf.setFont("Helvetica", 9)
    for c in _scoped().order_by(Complaint.created_at.desc()).limit(500).yield_per(200):
        pdf.drawString(40, y, f"{c.ticket_id} | {c.status} | {c.priority} | {c.category.name if c.category else ''} | {c.title[:55]}")
        y -= 15
        if y < 45:
            pdf.showPage()
            pdf.setFont("Helvetica", 9)
            y = height - 50
    pdf.save()
    stream.seek(0)
    audit(current_user.id, "COMPLAINTS_EXPORTED", "PDF export")
    db.session.commit()
    return send_file(stream, mimetype="application/pdf", as_attachment=True, download_name="complaints_report.pdf")


# ── complainant accounts ─────────────────────────────────────────────────────

@admin_bp.route("/users")
@permission_required(Perm.USERS_MANAGE)
def users():
    page = request.args.get("page", 1, type=int)
    search, status, role = request.args.get("q", "").strip(), request.args.get("status", ""), request.args.get("role", "user")
    query = User.query.order_by(User.created_at.desc())
    if role and role != "all":
        query = query.filter(User.role == role)
    if status and status != "all":
        query = query.filter(User.account_status == status)
    if search:
        like = f"%{search[:100]}%"
        query = query.filter(db.or_(User.full_name.ilike(like), User.email.ilike(like), User.department.ilike(like)))
    pagination = query.paginate(page=page, per_page=12, error_out=False)
    counts = dict(db.session.query(User.account_status, db.func.count(User.id)).filter(User.role == "user").group_by(User.account_status).all())
    user_stats = {"total_users": sum(counts.values()), "active_users": counts.get("active", 0),
                  "suspended_users": counts.get("suspended", 0), "deleted_users": counts.get("deleted", 0)}
    return render_template("admin/users.html", pagination=pagination, search=search, status=status, role=role, user_stats=user_stats)


@admin_bp.route("/users/<int:user_id>")
@permission_required(Perm.USERS_MANAGE)
def user_detail(user_id):
    managed_user = db.get_or_404(User, user_id)
    complaints = managed_user.complaints.order_by(Complaint.created_at.desc()).paginate(
        page=request.args.get("page", 1, type=int), per_page=10, error_out=False)
    return render_template("admin/user_detail.html", managed_user=managed_user, complaints=complaints)


def _user_action(fn, user_id: int, success: str):
    try:
        fn(user_id, current_user.id)
        flash(success, "success")
    except ValueError as exc:
        flash(str(exc), "danger")


@admin_bp.post("/users/<int:user_id>/suspend")
@permission_required(Perm.USERS_MANAGE)
def suspend_user(user_id):
    _user_action(SettingsService.suspend_user, user_id, "User suspended and signed out of all devices.")
    return redirect(request.referrer or url_for("admin.users"))


@admin_bp.post("/users/<int:user_id>/activate")
@permission_required(Perm.USERS_MANAGE)
def activate_user(user_id):
    _user_action(SettingsService.activate_user, user_id, "User account activated.")
    return redirect(request.referrer or url_for("admin.users"))


@admin_bp.post("/users/<int:user_id>/delete")
@permission_required(Perm.USERS_MANAGE)
def delete_user(user_id):
    _user_action(SettingsService.soft_delete_user, user_id,
                 "User deleted. Complaint records were preserved for reporting and audit history.")
    return redirect(url_for("admin.users"))


@admin_bp.post("/users/<int:user_id>/reset-password")
@permission_required(Perm.USERS_MANAGE)
def reset_user_password(user_id):
    alphabet = string.ascii_letters + string.digits
    temporary = "Tmp" + "".join(secrets.choice(alphabet) for _ in range(9)) + str(secrets.randbelow(10))
    try:
        SettingsService.reset_user_password(user_id, current_user.id, temporary)
        flash(f"Temporary password: {temporary} — share it securely; the user must change it at next sign-in.", "warning")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(request.referrer or url_for("admin.users"))


# ── notifications & audit ────────────────────────────────────────────────────

@admin_bp.route("/notifications")
@staff_required
def notifications():
    items = Notification.query.filter_by(user_id=current_user.id).order_by(Notification.created_at.desc()).limit(60).all()
    unread_count = sum(1 for n in items if not n.is_read)
    return render_template("admin/notifications.html", notifications=items, unread_count=unread_count,
                           stats=AnalyticsService.overview(current_user))


@admin_bp.post("/notifications/mark-read")
@staff_required
def mark_notifications_read():
    SettingsService.mark_notifications_read(current_user.id)
    flash("Notifications marked as read.", "success")
    return redirect(url_for("admin.notifications"))


@admin_bp.route("/audit-logs")
@permission_required(Perm.AUDIT_VIEW)
def audit_logs():
    pagination = AuditLog.query.order_by(AuditLog.created_at.desc()).paginate(
        page=request.args.get("page", 1, type=int), per_page=25, error_out=False)
    return render_template("admin/audit_logs.html", pagination=pagination)


# ── settings ─────────────────────────────────────────────────────────────────

@admin_bp.route("/settings", methods=["GET", "POST"])
@permission_required(Perm.CATALOG_MANAGE)
def settings():
    departments = Department.query.order_by(Department.name).all()
    staff_form = StaffAccountForm(prefix="staff")
    staff_form.role.choices = assignable_roles(current_user)
    staff_form.department_id.choices = [(0, "— none —")] + [(d.id, d.name) for d in departments if d.is_active]
    category_form, department_form = CategoryForm(prefix="category"), DepartmentForm(prefix="department")
    kb_form, cleanup_form, system_form = KnowledgeBaseForm(prefix="kb"), CleanupForm(prefix="cleanup"), SystemInfoForm(prefix="system")

    if request.method == "GET":
        for field in ("system_name", "institution_name", "support_email", "support_phone"):
            getattr(system_form, field).data = SettingsService.get(field)

    if staff_form.submit.data and staff_form.validate_on_submit():
        if not can_manage_account(current_user, staff_form.role.data):
            abort(403)
        if User.query.filter_by(email=staff_form.email.data.lower().strip()).first():
            flash("An account with that email already exists.", "warning")
        else:
            try:
                SettingsService.create_staff_account(staff_form.full_name.data, staff_form.email.data, staff_form.password.data,
                                                     staff_form.role.data, staff_form.department_id.data or None, current_user.id)
                flash("Account created. They'll be asked to choose their own password at first sign-in.", "success")
            except ValueError as exc:
                flash(str(exc), "danger")
        return redirect(url_for("admin.settings") + "#adminManager")

    if category_form.submit.data and category_form.validate_on_submit():
        if ComplaintCategory.query.filter(db.func.lower(ComplaintCategory.name) == category_form.name.data.lower().strip()).first():
            flash("This complaint category already exists.", "warning")
        else:
            SettingsService.create_category(category_form.name.data, category_form.description.data or "", current_user.id)
            flash("Complaint category added.", "success")
        return redirect(url_for("admin.settings") + "#categoryManager")

    if department_form.submit.data and department_form.validate_on_submit():
        if Department.query.filter(db.func.lower(Department.name) == department_form.name.data.lower().strip()).first():
            flash("This department already exists.", "warning")
        else:
            SettingsService.create_department(department_form.name.data, department_form.description.data or "", current_user.id)
            flash("Department added.", "success")
        return redirect(url_for("admin.settings") + "#departmentManager")

    if kb_form.submit.data and kb_form.validate_on_submit():
        SettingsService.create_kb(kb_form.title.data, kb_form.keywords.data or "", kb_form.solution.data, current_user.id)
        flash("Knowledge base article added.", "success")
        return redirect(url_for("admin.settings") + "#kbManager")

    if cleanup_form.submit.data and cleanup_form.validate_on_submit():
        if not has_permission(current_user, Perm.DATA_PURGE):
            abort(403)
        if cleanup_form.confirm_text.data.strip().upper() != "DELETE":
            flash("Cleanup cancelled. You must type DELETE to confirm.", "danger")
        else:
            count = SettingsService.delete_old_complaints(int(cleanup_form.older_than_days.data), cleanup_form.status.data, current_user.id)
            flash(f"{count} old complaint(s) deleted.", "success")
        return redirect(url_for("admin.settings") + "#cleanup")

    if system_form.submit.data and system_form.validate_on_submit():
        if not has_permission(current_user, Perm.SETTINGS_MANAGE):
            abort(403)
        SettingsService.set_many({f: getattr(system_form, f).data for f in ("system_name", "institution_name", "support_email", "support_phone")},
                                 current_user.id)
        flash("System information updated.", "success")
        return redirect(url_for("admin.settings") + "#systemInfo")

    staff_accounts = (User.query.filter(User.role.in_(STAFF_ROLES), User.account_status != "deleted")
                      .order_by(User.role.desc(), User.full_name).all())
    return render_template("admin/settings.html", admin_form=staff_form, category_form=category_form,
                           department_form=department_form, kb_form=kb_form, cleanup_form=cleanup_form, system_form=system_form,
                           admins=staff_accounts, categories=ComplaintCategory.query.order_by(ComplaintCategory.name).all(),
                           departments=departments, articles=KnowledgeBaseArticle.query.order_by(KnowledgeBaseArticle.created_at.desc()).all(),
                           stats=AnalyticsService.overview(current_user), can_manage_account=can_manage_account)


@admin_bp.post("/settings/admins/<int:admin_id>/delete")
@permission_required(Perm.STAFF_MANAGE)
def delete_admin(admin_id):
    target = db.get_or_404(User, admin_id)
    if not can_manage_account(current_user, target):
        abort(403)
    if SettingsService.remove_staff_account(admin_id, current_user.id):
        flash("Account removed and signed out. History is preserved.", "success")
    else:
        flash("That account can't be removed (yourself, or the last super admin).", "danger")
    return redirect(url_for("admin.settings") + "#adminManager")


@admin_bp.post("/settings/categories/<int:category_id>/toggle")
@permission_required(Perm.CATALOG_MANAGE)
def toggle_category(category_id):
    category = SettingsService.toggle_category(category_id, current_user.id)
    flash(f"{category.name} is now {'active' if category.is_active else 'inactive'}.", "success")
    return redirect(url_for("admin.settings") + "#categoryManager")


@admin_bp.post("/settings/categories/<int:category_id>/delete")
@permission_required(Perm.CATALOG_MANAGE)
def delete_category(category_id):
    if SettingsService.delete_category(category_id, current_user.id):
        flash("Category deleted.", "success")
    else:
        flash("This category already has complaints, so it was deactivated instead of deleted.", "warning")
    return redirect(url_for("admin.settings") + "#categoryManager")


@admin_bp.post("/settings/departments/<int:department_id>/toggle")
@permission_required(Perm.CATALOG_MANAGE)
def toggle_department(department_id):
    department = SettingsService.toggle_department(department_id, current_user.id)
    flash(f"{department.name} is now {'active' if department.is_active else 'inactive'}.", "success")
    return redirect(url_for("admin.settings") + "#departmentManager")


@admin_bp.post("/settings/kb/<int:article_id>/toggle")
@permission_required(Perm.CATALOG_MANAGE)
def toggle_kb(article_id):
    article = SettingsService.toggle_kb(article_id, current_user.id)
    flash(f"Knowledge base article is now {'active' if article.is_active else 'inactive'}.", "success")
    return redirect(url_for("admin.settings") + "#kbManager")


@admin_bp.post("/settings/chatbot-logs/clear")
@permission_required(Perm.DATA_PURGE)
def clear_chatbot_logs():
    flash(f"{SettingsService.clear_chatbot_logs(current_user.id)} chatbot log(s) cleared.", "success")
    return redirect(url_for("admin.settings") + "#cleanup")
