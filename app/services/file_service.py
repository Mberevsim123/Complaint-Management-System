"""Private attachment storage. Files live outside ``static/`` and are served only
through an authorised route (owner, department staff, or admins)."""
from __future__ import annotations

import shutil
from pathlib import Path
from uuid import uuid4

from flask import current_app
from werkzeug.utils import secure_filename

from app.extensions import db
from app.security.uploads import UploadRejected, inspect_upload
from app.utils.time import utcnow


def upload_root() -> Path:
    root = Path(current_app.config.get("UPLOAD_FOLDER") or Path(current_app.instance_path) / "uploads")
    root.mkdir(parents=True, exist_ok=True)
    return root


class FileService:
    @staticmethod
    def store(complaint_id: int, uploader_id: int, file_storage):
        """Validate and persist an upload. Raises :class:`UploadRejected` with a user-safe message."""
        from app.models import ComplaintAttachment, ComplaintTimeline

        if not file_storage or not file_storage.filename:
            return None
        original = secure_filename(file_storage.filename) or "upload"
        data = file_storage.read()
        limit = current_app.config.get("MAX_CONTENT_LENGTH") or 8 * 1024 * 1024
        if len(data) > limit:
            raise UploadRejected(f"Files must be smaller than {limit // (1024 * 1024)} MB.")
        ext, content_type = inspect_upload(original, data)
        relative = Path(utcnow().strftime("%Y/%m")) / f"{uuid4().hex}.{ext}"
        target = upload_root() / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        attachment = ComplaintAttachment(complaint_id=complaint_id, uploaded_by_id=uploader_id, filename=target.name,
                                         original_filename=original[:255], file_path=relative.as_posix(),
                                         content_type=content_type, size_bytes=len(data))
        db.session.add(attachment)
        db.session.add(ComplaintTimeline(complaint_id=complaint_id, actor_id=uploader_id,
                                         title="Attachment Uploaded", note=original[:240]))
        return attachment

    @staticmethod
    def path_for(attachment) -> Path | None:
        root = upload_root().resolve()
        candidate = (root / attachment.file_path).resolve()
        if root not in candidate.parents or not candidate.is_file():
            return None
        return candidate

    @staticmethod
    def migrate_public_uploads() -> int:
        """Move files uploaded by older versions out of the public ``static/uploads`` folder."""
        from app.models import ComplaintAttachment

        legacy_root = Path(current_app.root_path) / "static"
        moved = 0
        for attachment in ComplaintAttachment.query.filter(ComplaintAttachment.file_path.like("uploads/%")).all():
            source = legacy_root / attachment.file_path
            relative = Path("legacy") / Path(attachment.file_path).name
            if source.is_file():
                destination = upload_root() / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), destination)
                moved += 1
            attachment.file_path = relative.as_posix()
        if moved or db.session.dirty:
            db.session.commit()
        return moved


__all__ = ["FileService", "UploadRejected", "upload_root"]
