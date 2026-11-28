from flask_wtf import FlaskForm
from flask_wtf.file import FileAllowed, FileField
from wtforms import BooleanField, DateField, IntegerField, PasswordField, SelectField, StringField, SubmitField, TextAreaField
from wtforms.validators import DataRequired, Email, EqualTo, Length, NumberRange, Optional, Regexp, ValidationError

from app.models import PRIORITIES, STATUSES
from app.security.passwords import StrongPassword
from app.security.uploads import ALLOWED_EXTENSIONS

_FILES = FileAllowed(sorted(ALLOWED_EXTENSIONS), "Images, PDFs and Word documents only")
_PRIORITY_CHOICES = [(p, p) for p in PRIORITIES]


class RegisterForm(FlaskForm):
    full_name = StringField("Full Name", validators=[DataRequired(), Length(min=3, max=120)])
    email = StringField("Email", validators=[DataRequired(), Email(), Length(max=120)])
    password = PasswordField("Password", validators=[DataRequired(), StrongPassword(email_field="email")])
    confirm_password = PasswordField("Confirm Password", validators=[DataRequired(), EqualTo("password", "Passwords must match.")])
    submit = SubmitField("Create Account")


class LoginForm(FlaskForm):
    email = StringField("Email", validators=[DataRequired(), Email(), Length(max=120)])
    password = PasswordField("Password", validators=[DataRequired(), Length(max=128)])
    submit = SubmitField("Login")


def _not_future(form, field):
    from app.utils.time import utcnow

    if field.data and field.data > utcnow().date():
        raise ValidationError("The date can't be in the future.")


class ComplaintForm(FlaskForm):
    title = StringField("Complaint title", validators=[DataRequired(), Length(min=5, max=160)])
    description = TextAreaField("What happened?", validators=[DataRequired(), Length(min=20, max=5000)])
    category = SelectField("Category", coerce=int, validators=[DataRequired(message="Choose a category.")])
    priority = SelectField("Urgency", choices=_PRIORITY_CHOICES, default="Medium")
    location = StringField("Location", validators=[Optional(), Length(max=160)])
    occurred_on = DateField("Date it happened", validators=[Optional(), _not_future])
    attachment = FileField("Evidence", validators=[Optional(), _FILES])
    submit = SubmitField("Submit complaint")


_PHONE = Regexp(r"^\+?[0-9 ()-]{7,20}$", message="Enter a valid phone number (digits, spaces, + ( ) -).")


class ProfileForm(FlaskForm):
    full_name = StringField("Full name", validators=[DataRequired(), Length(min=3, max=120)])
    phone = StringField("Phone number", validators=[Optional(), _PHONE])
    identifier = StringField("Matric / ID number", validators=[Optional(), Length(max=40)])
    department = StringField("Faculty / Department", validators=[Optional(), Length(max=80)])
    email_notifications = BooleanField("Email me when my tickets are updated")
    submit = SubmitField("Save changes")


class EmailChangeForm(FlaskForm):
    new_email = StringField("New email address", validators=[DataRequired(), Email(), Length(max=120)])
    password = PasswordField("Confirm with your password", validators=[DataRequired()])
    submit = SubmitField("Update email")


class ResponseForm(FlaskForm):
    status = SelectField("Status", choices=[(s, s) for s in STATUSES])
    category_id = SelectField("Category", coerce=int, validators=[Optional()])
    department_id = SelectField("Department", coerce=int, validators=[Optional()])
    assignee_id = SelectField("Assignee", coerce=int, validators=[Optional()])
    message = TextAreaField("Reply to complainant", validators=[Optional(), Length(max=5000)])
    internal = BooleanField("Internal note — hidden from the complainant (status unchanged)")
    submit = SubmitField("Save Update")


class UserReplyForm(FlaskForm):
    message = TextAreaField("Message", validators=[DataRequired(), Length(min=3, max=5000)])
    attachment = FileField("Attach File", validators=[Optional(), _FILES])
    submit = SubmitField("Send Reply")


class RatingForm(FlaskForm):
    rating = IntegerField("Rating", validators=[DataRequired(), NumberRange(min=1, max=5)])
    comment = TextAreaField("Comment (optional)", validators=[Optional(), Length(max=500)])
    submit = SubmitField("Submit Feedback")


class ReopenForm(FlaskForm):
    reason = TextAreaField("What still isn't fixed?", validators=[DataRequired(), Length(min=5, max=1000)])
    submit = SubmitField("Reopen Ticket")


class MergeForm(FlaskForm):
    target_ticket = StringField("Merge into ticket ID", validators=[DataRequired(), Length(max=40)])
    submit = SubmitField("Merge Duplicate")


class StaffAccountForm(FlaskForm):
    full_name = StringField("Full Name", validators=[DataRequired(), Length(min=3, max=120)])
    email = StringField("Email Address", validators=[DataRequired(), Email(), Length(max=120)])
    role = SelectField("Role", choices=[])
    department_id = SelectField("Department (required for staff)", coerce=int, validators=[Optional()])
    password = PasswordField("Temporary Password", validators=[DataRequired(), StrongPassword(email_field="email")])
    confirm_password = PasswordField("Confirm Password", validators=[DataRequired(), EqualTo("password", "Passwords must match.")])
    submit = SubmitField("Create Account")


AdminCreateForm = StaffAccountForm  # backwards-compatible name


class CategoryForm(FlaskForm):
    name = StringField("Category Name", validators=[DataRequired(), Length(min=2, max=80)])
    description = StringField("Description", validators=[Length(max=255)])
    submit = SubmitField("Save Category")


class DepartmentForm(FlaskForm):
    name = StringField("Department Name", validators=[DataRequired(), Length(min=2, max=100)])
    description = StringField("Description", validators=[Length(max=255)])
    submit = SubmitField("Save Department")


class KnowledgeBaseForm(FlaskForm):
    title = StringField("FAQ/Knowledge Base Title", validators=[DataRequired(), Length(min=3, max=160)])
    keywords = StringField("Keywords", validators=[Length(max=255)])
    solution = TextAreaField("Solution / Suggested Response", validators=[DataRequired(), Length(min=10, max=3000)])
    submit = SubmitField("Save Article")


class CleanupForm(FlaskForm):
    status = SelectField("Complaint Type", choices=[("resolved_closed", "Resolved/Closed complaints"), ("all", "All complaints")])
    older_than_days = SelectField("Older Than", choices=[("30", "30 days"), ("60", "60 days"), ("90", "90 days"),
                                                         ("180", "180 days"), ("365", "1 year")])
    confirm_text = StringField("Type DELETE to confirm", validators=[DataRequired()])
    submit = SubmitField("Delete Old Complaints")


class SystemInfoForm(FlaskForm):
    system_name = StringField("System Name", validators=[DataRequired(), Length(min=3, max=120)])
    institution_name = StringField("Institution/Company Name", validators=[DataRequired(), Length(min=3, max=160)])
    support_email = StringField("Support Email", validators=[DataRequired(), Email()])
    support_phone = StringField("Support Phone", validators=[Length(max=40)])
    submit = SubmitField("Save System Information")


class ForgotPasswordForm(FlaskForm):
    email = StringField("Email Address", validators=[DataRequired(), Email(), Length(max=120)])
    submit = SubmitField("Send Reset Link")


class ResetPasswordForm(FlaskForm):
    password = PasswordField("New Password", validators=[DataRequired(), StrongPassword()])
    confirm_password = PasswordField("Confirm New Password", validators=[DataRequired(), EqualTo("password", "Passwords must match.")])
    submit = SubmitField("Reset Password")


class ChangePasswordForm(FlaskForm):
    current_password = PasswordField("Current Password", validators=[DataRequired()])
    new_password = PasswordField("New Password", validators=[DataRequired(), StrongPassword()])
    confirm_password = PasswordField("Confirm New Password", validators=[DataRequired(), EqualTo("new_password", "Passwords must match.")])
    submit = SubmitField("Change Password")
