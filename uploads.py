"""
uploads.py - safe handling of uploaded files (profile photos and leave documents).

Safety rules applied to every upload:
  * the original file name is never used on disk - a random name is generated;
  * the file CONTENT is checked (magic bytes), not just the extension;
  * size limits (2 MB photos, 5 MB documents - the app-wide limit is also 5 MB);
  * profile photos are re-encoded as a 256x256 PNG when Pillow is installed, which strips
    metadata and anything that is not really pixel data.
"""
import io
import os
import secrets
from pathlib import Path

from flask import current_app

PHOTO_MAX_BYTES = 2 * 1024 * 1024
DOC_MAX_BYTES = 5 * 1024 * 1024

IMAGE_SIGNATURES = {
    ".png": lambda d: d.startswith(b"\x89PNG\r\n\x1a\n"),
    ".jpg": lambda d: d.startswith(b"\xff\xd8\xff"),
    ".jpeg": lambda d: d.startswith(b"\xff\xd8\xff"),
    ".webp": lambda d: d[:4] == b"RIFF" and d[8:12] == b"WEBP",
}
DOC_SIGNATURES = dict(IMAGE_SIGNATURES)
DOC_SIGNATURES.update({
    ".pdf": lambda d: d.startswith(b"%PDF-"),
    ".docx": lambda d: d.startswith(b"PK\x03\x04"),
    ".doc": lambda d: d.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"),
})


class UploadError(Exception):
    """A problem with the uploaded file; the message is safe to show to the user."""


def _folder(name):
    path = Path(current_app.config["UPLOAD_FOLDER"]) / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def _read(file_storage, limit):
    data = file_storage.read(limit + 1)
    if len(data) > limit:
        raise UploadError(f"The file is too large (maximum {limit // (1024 * 1024)} MB).")
    if not data:
        raise UploadError("The file is empty.")
    return data


def _extension(file_storage, signatures):
    original = (file_storage.filename or "").strip()
    ext = os.path.splitext(original)[1].lower()
    if ext not in signatures:
        allowed = ", ".join(sorted(e.lstrip(".") for e in signatures))
        raise UploadError(f"This file type is not allowed. Allowed: {allowed}.")
    return ext, original


def save_profile_photo(file_storage):
    """Validate and store a profile photo. Returns the stored file name."""
    ext, _ = _extension(file_storage, IMAGE_SIGNATURES)
    data = _read(file_storage, PHOTO_MAX_BYTES)
    if not IMAGE_SIGNATURES[ext](data):
        raise UploadError("That file is not a valid image.")
    name = secrets.token_hex(16)
    try:
        from PIL import Image, ImageOps
        try:
            image = Image.open(io.BytesIO(data))
            image.load()
        except Exception:
            raise UploadError("That file is not a valid image.")
        image = ImageOps.fit(image.convert("RGBA"), (256, 256))
        stored = name + ".png"
        image.save(_folder("avatars") / stored, "PNG")
        return stored
    except ImportError:                       # Pillow missing: keep the validated original bytes
        stored = name + (".jpg" if ext == ".jpeg" else ext)
        (_folder("avatars") / stored).write_bytes(data)
        return stored


def save_document(file_storage):
    """Validate and store a leave document. Returns (stored name, display name)."""
    ext, original = _extension(file_storage, DOC_SIGNATURES)
    data = _read(file_storage, DOC_MAX_BYTES)
    if not DOC_SIGNATURES[ext](data):
        raise UploadError("The file content does not match its type. Upload a real PDF, image or Word document.")
    stored = secrets.token_hex(16) + ext
    (_folder("leave_documents") / stored).write_bytes(data)
    safe_display = "".join(c for c in os.path.basename(original) if c.isalnum() or c in " ._-()")[:100] or "document" + ext
    return stored, safe_display


def delete_stored(subfolder, filename):
    if not filename:
        return
    path = _folder(subfolder) / os.path.basename(filename)
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def stored_path(subfolder, filename):
    return _folder(subfolder) / os.path.basename(filename)
