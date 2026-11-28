"""Upload validation by *content* (magic bytes), not just by file extension."""
from __future__ import annotations

import io
import zipfile
from typing import Final

ALLOWED_EXTENSIONS: Final = frozenset({"jpg", "jpeg", "png", "pdf", "doc", "docx"})

_SIGNATURES: Final[dict[str, tuple[bytes, ...]]] = {
    "jpg": (b"\xff\xd8\xff",),
    "jpeg": (b"\xff\xd8\xff",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "pdf": (b"%PDF-",),
    "doc": (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",),
    "docx": (b"PK\x03\x04",),
}
CONTENT_TYPES: Final = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "pdf": "application/pdf",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
INLINE_SAFE: Final = frozenset({"image/jpeg", "image/png", "application/pdf"})


class UploadRejected(ValueError):
    """Raised when an upload fails validation; message is safe to show users."""


def inspect_upload(filename: str, data: bytes) -> tuple[str, str]:
    """Validate ``data`` against ``filename``'s extension. Returns ``(ext, content_type)``."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in ALLOWED_EXTENSIONS:
        raise UploadRejected("Only JPG, PNG, PDF, DOC and DOCX files are allowed.")
    if not data:
        raise UploadRejected("The uploaded file is empty.")
    if not any(data.startswith(sig) for sig in _SIGNATURES[ext]):
        raise UploadRejected("The file's contents don't match its extension.")
    if ext == "docx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if "word/document.xml" not in archive.namelist():
                    raise UploadRejected("This is not a valid Word document.")
        except zipfile.BadZipFile as exc:
            raise UploadRejected("This is not a valid Word document.") from exc
    return ext, CONTENT_TYPES[ext]
