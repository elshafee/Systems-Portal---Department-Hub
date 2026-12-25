"""The stored files of a document: its scan settings, and removing its files."""

import os

from config import GENERATED_FOLDER, UPLOAD_FOLDER


def scan_options(doc):
    """Saved stamp settings of a scanned document ({} for any other)."""
    from services.letter_builder import load_options

    return (load_options(doc) or {}).get("scan") or {}


def delete_file(name, folder, office_code):
    """Remove one stored file from this machine and from OneDrive."""
    if not name:
        return
    try:
        os.remove(os.path.join(folder, os.path.basename(name)))
    except OSError:
        pass
    if os.environ.get("ONEDRIVE_SHARE_URL"):
        from services.onedrive import delete_file_from_share

        delete_file_from_share(name, office_code=office_code)


def delete_document_files(doc):
    """Files of a document that is being deleted for good."""
    delete_file(doc.generated_filename, GENERATED_FOLDER, doc.office_code)
    delete_file(doc.generated_pdf_filename, GENERATED_FOLDER, doc.office_code)
    delete_file(scan_options(doc).get("source"), UPLOAD_FOLDER, doc.office_code)
