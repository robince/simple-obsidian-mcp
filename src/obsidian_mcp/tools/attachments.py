from __future__ import annotations

import mimetypes
from pathlib import Path

from ..config import get_config
from ..storage.filesystem import VaultStorage
from ..storage.policy import InvalidFileTypeError

_ALLOWED_ATTACHMENT_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".tif", ".tiff",
    ".pdf", ".zip", ".gz", ".tar", ".7z", ".rar", ".epub", ".docx", ".xlsx", ".pptx",
    ".odt", ".ods", ".odp", ".mp3", ".wav", ".m4a", ".ogg", ".flac", ".mp4", ".webm",
    ".mov", ".avi", ".woff", ".woff2", ".ttf", ".otf", ".csv", ".txt",
}


class AttachmentTooLargeError(ValueError):
    """An attachment exceeds the configured write-size limit."""


def validate_attachment_path(path: str, *, write: bool = False) -> str:
    """Apply attachment-specific policy after the vault policy."""
    canonical = VaultStorage.from_config().resolve_write(path) if write else VaultStorage.from_config().resolve_read(path)
    parts = Path(canonical.relative).parts
    if any(part.startswith(".") for part in parts):
        raise InvalidFileTypeError("Hidden files and directories are not attachments")
    if write and Path(canonical.relative).suffix.lower() not in _ALLOWED_ATTACHMENT_SUFFIXES:
        raise InvalidFileTypeError("Attachment writes require an approved binary attachment extension")
    return canonical.relative


def write_attachment_bytes(path: str, data: bytes) -> dict:
    """Write raw bytes for the server's direct HTTP upload route."""
    cfg = get_config()
    storage = VaultStorage.from_config(cfg)
    path = validate_attachment_path(path, write=True)
    if len(data) > cfg.max_attachment_bytes:
        raise AttachmentTooLargeError(
            f"Attachment exceeds MAX_ATTACHMENT_BYTES ({cfg.max_attachment_bytes} bytes)"
        )

    storage.write_bytes_atomic(path, data)

    mime, _ = mimetypes.guess_type(path)
    return {
        "path": path,
        "status": "written",
        "size_bytes": len(data),
        "mime_type": mime or "application/octet-stream",
    }
