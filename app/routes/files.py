"""Authorised attachment downloads (attachments are never publicly reachable)."""
from flask import Blueprint, abort, send_file
from flask_login import current_user, login_required

from app.extensions import db
from app.models import ComplaintAttachment
from app.security.rbac import can_access_complaint
from app.security.uploads import INLINE_SAFE
from app.services.file_service import FileService

files_bp = Blueprint("files", __name__)


@files_bp.get("/files/<int:attachment_id>")
@login_required
def download(attachment_id: int):
    attachment = db.get_or_404(ComplaintAttachment, attachment_id)
    if not can_access_complaint(current_user, attachment.complaint):
        abort(404)  # don't confirm the file exists
    path = FileService.path_for(attachment)
    if path is None:
        abort(404)
    mimetype = attachment.content_type or "application/octet-stream"
    response = send_file(path, mimetype=mimetype, as_attachment=mimetype not in INLINE_SAFE,
                         download_name=attachment.original_filename, max_age=0)
    response.headers["Content-Security-Policy"] = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox"
    return response
