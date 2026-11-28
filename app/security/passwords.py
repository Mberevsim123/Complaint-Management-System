"""Password policy (NIST 800-63B inspired: length + deny-list, no arbitrary rotation)."""
from __future__ import annotations

import re

from wtforms.validators import ValidationError

MIN_LENGTH = 8
MAX_LENGTH = 128
_COMMON = frozenset({
    "password", "password1", "password123", "12345678", "123456789", "1234567890", "qwerty123", "qwertyuiop",
    "iloveyou", "admin123", "admin@123", "welcome1", "letmein1", "abc12345", "passw0rd", "11111111", "00000000",
    "changeme", "changeme1", "football1", "monkey123", "sunshine1", "princess1", "dragon123", "trustno1",
})


def password_problems(password: str, email: str | None = None) -> list[str]:
    """Return human-readable reasons the password is weak (empty list = acceptable)."""
    problems: list[str] = []
    if len(password) < MIN_LENGTH:
        problems.append(f"Use at least {MIN_LENGTH} characters.")
    if len(password) > MAX_LENGTH:
        problems.append(f"Use at most {MAX_LENGTH} characters.")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        problems.append("Include both letters and numbers.")
    if password.lower() in _COMMON:
        problems.append("This password is too common.")
    local = (email or "").split("@")[0].lower()
    if len(local) >= 4 and local in password.lower():
        problems.append("Don't include your email name in the password.")
    return problems


class StrongPassword:
    """WTForms validator. ``email_field`` lets it compare against the user's email."""

    def __init__(self, email_field: str | None = None) -> None:
        self.email_field = email_field

    def __call__(self, form, field) -> None:
        email = None
        if self.email_field and getattr(form, self.email_field, None) is not None:
            email = getattr(form, self.email_field).data
        elif getattr(form, "_email_hint", None):
            email = form._email_hint
        problems = password_problems(field.data or "", email)
        if problems:
            raise ValidationError(" ".join(problems))
