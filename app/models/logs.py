from app.extensions import db
from app.utils.time import utcnow


class ChatbotLog(db.Model):
    __tablename__ = "chatbot_logs"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    message = db.Column(db.Text, nullable=False)
    response = db.Column(db.Text, nullable=False)
    intent = db.Column(db.String(80), default="complaint")
    provider = db.Column(db.String(60), nullable=True)      # which AI provider answered ("rules" = offline)
    latency_ms = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, index=True)


class Notification(db.Model):
    __tablename__ = "notifications"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    title = db.Column(db.String(160), nullable=False)
    message = db.Column(db.String(255), nullable=False)
    link = db.Column(db.String(255), nullable=True)
    is_read = db.Column(db.Boolean, default=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, index=True)


class AuditLog(db.Model):
    __tablename__ = "audit_logs"
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    action = db.Column(db.String(120), nullable=False)
    details = db.Column(db.String(255), default="")
    ip = db.Column(db.String(45), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, index=True)


class LoginAttempt(db.Model):
    """Every sign-in / reset attempt; drives account lockout and IP throttling."""

    __tablename__ = "login_attempts"
    __table_args__ = (db.Index("ix_login_attempts_email_time", "email", "created_at"),
                      db.Index("ix_login_attempts_ip_time", "ip", "created_at"))
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), nullable=False)
    ip = db.Column(db.String(45), nullable=False, default="unknown")
    kind = db.Column(db.String(20), nullable=False, default="login")   # login | reset
    success = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
