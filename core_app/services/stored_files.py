"""
services/stored_files.py
Files uploaded by the users (incoming letters, council attachments): saved on this machine and on
OneDrive, and fetched back from OneDrive when the server no longer has them (Vercel keeps nothing).
"""

import os
import re
import uuid

VIEWABLE = {"pdf", "docx", "jpg", "jpeg", "png"}
MIME = {
    "pdf": "application/pdf",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
_SIGNATURES = {
    "pdf": b"%PDF-",
    "docx": b"PK\x03\x04",
    "png": b"\x89PNG",
    "jpg": b"\xff\xd8\xff",
    "jpeg": b"\xff\xd8\xff",
}


class FileError(ValueError):
    """The upload cannot be accepted; the message is shown to the user."""


def extension(name):
    return name.rsplit(".", 1)[-1].lower() if "." in (name or "") else ""


def shown_name(name):
    """The user's own file name, for display only (never used as a path)."""
    return re.split(r"[\\/]", name or "")[-1].strip()[-200:]


def save_upload(upload, folder, prefix, office_code, month_year):
    """Save an uploaded file. Returns (stored name, name to show, warning or None)."""
    ext = extension(upload.filename)
    if ext not in VIEWABLE:
        raise FileError("نوع الملف غير مدعوم. المسموح: PDF أو Word (.docx) أو JPG أو PNG.")
    data = upload.read()
    if _SIGNATURES[ext] not in data[:1024]:
        raise FileError("الملف تالف أو أن محتواه لا يطابق نوعه.")
    # "..._12-2026.pdf" is what puts a file in the folder of its month on OneDrive
    name = f"{prefix}_{uuid.uuid4().hex[:10]}_{office_code}_{month_year}.{ext}"
    path = os.path.join(folder, name)
    with open(path, "wb") as f:
        f.write(data)
    warning = None
    if os.environ.get("ONEDRIVE_SHARE_URL"):
        from services.onedrive import upload_file_to_share

        if not upload_file_to_share(path, name, office_code=office_code):
            if os.environ.get("VERCEL") == "1":  # nothing stays on the server: the file would be lost
                raise FileError("تعذر حفظ الملف على OneDrive. حاول مرة أخرى.")
            warning = "حُفظ الملف على هذا الجهاز، لكن تعذر رفعه إلى OneDrive."
    return name, shown_name(upload.filename) or name, warning


def local_path(name, folder, office_code):
    """Path of a stored file, fetched from OneDrive when it is not here. None if it is gone."""
    if not name:
        return None
    path = os.path.join(folder, os.path.basename(name))
    if not os.path.exists(path) and os.environ.get("ONEDRIVE_SHARE_URL"):
        from services.onedrive import download_file_from_share

        part = f"{path}.{uuid.uuid4().hex[:6]}.part"  # several people may open it at the same moment
        if download_file_from_share(name, part, office_code=office_code):
            os.replace(part, path)
        elif os.path.exists(part):
            os.remove(part)
    return path if os.path.exists(path) and os.path.getsize(path) else None
