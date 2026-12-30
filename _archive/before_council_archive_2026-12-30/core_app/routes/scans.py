"""Scanned paper documents: printing the number on the PDF."""

import json
import os
import re
from datetime import datetime

from access import is_current_user_admin, login_required, user_can_access_office
from config import GENERATED_FOLDER, UPLOAD_FOLDER
from flask import abort, flash, jsonify, redirect, render_template, request, send_file, session, url_for
from models import Document, db
from services.document_files import scan_options
from services.numbering import build_full_code, get_next_serial


def scan_source_path(doc):
    """Local path of the untouched scan, fetched from OneDrive when needed. None if it is gone."""
    name = scan_options(doc).get("source")
    if not name:
        return None
    path = os.path.join(UPLOAD_FOLDER, name)
    if not os.path.exists(path) and os.environ.get("ONEDRIVE_SHARE_URL"):
        from services.onedrive import download_file_from_share

        download_file_from_share(name, path, office_code=doc.office_code)
    return path if os.path.exists(path) and os.path.getsize(path) else None


def number_for_scan(args, office_code, doc=None):
    """(serial, full_code, date, taken) for the date and the optional manual number sent by the stamp page."""
    try:
        date = datetime.strptime((args.get("date") or "").strip(), "%Y-%m-%d")
    except ValueError:
        raise ValueError("اختر تاريخاً صحيحاً.") from None
    if not 1990 <= date.year <= datetime.now().year + 1:
        raise ValueError("سنة التاريخ غير صحيحة.")
    typed = (args.get("serial") or "").strip()
    if typed:
        if not typed.isdecimal() or not 1 <= int(typed) <= 999999:
            raise ValueError("الرقم المسلسل يجب أن يكون رقماً صحيحاً أكبر من صفر.")
        serial = int(typed)
    elif doc and (doc.month, doc.year) == (date.month, date.year):
        serial = doc.serial_number
    else:
        serial = get_next_serial(date.month, date.year, office_code=office_code)
    from services.numbering import serial_taken

    taken = serial_taken(serial, date.month, date.year, office_code, doc.id if doc else None)
    return serial, build_full_code(serial, date.month, date.year, office_code=office_code, day=date.day), date, taken


def scan_doc_or_none(doc_id):
    """(doc, problem): the scanned document being changed, if this user may change it."""
    if not doc_id:
        return None, None
    doc = db.session.get(Document, doc_id)
    if not doc or doc.doc_type != "scanned":
        return None, "المستند غير موجود."
    if not user_can_access_office(doc.office_code):
        return None, "ليس لديك صلاحية للوصول إلى هذا المستند."
    return doc, None


def register(app):
    @app.route("/stamp")
    @app.route("/stamp/<int:doc_id>")
    @login_required
    def stamp(doc_id=None):
        """Upload scanned PDFs and choose where the number is printed; with an id, change one already saved."""
        from offices import get_current_office

        doc, problem = scan_doc_or_none(doc_id)
        office_code = doc.office_code if doc else get_current_office()["code"]
        if not problem and not user_can_access_office(office_code):
            problem = "ليس لديك صلاحية على هذا القسم."
        if problem:
            flash(problem, "danger")
            return redirect(url_for("documents") if doc_id else url_for("portal"))
        saved = None
        if doc:
            if not scan_source_path(doc):
                flash("ملف المسح الأصلي غير متاح، لذلك لا يمكن تعديل مكان الرقم.", "warning")
                return redirect(url_for("documents"))
            opts = scan_options(doc)
            saved = {
                "id": doc.id,
                "code": doc.full_code,
                "serial": doc.serial_number,
                "title": doc.file_title or "",
                "subject": doc.subject or "",
                "sender": doc.sender or "",
                "recipient": doc.recipient or "",
                "date": opts.get("date") or f"{doc.year}-{doc.month:02d}-01",
                "stamp": opts.get("stamp") or {},
                "source": url_for("stamp_source", doc_id=doc.id),
            }
        # Vercel refuses requests over 4.5 MB: the page shrinks bigger scans to fit
        limit = 4_200_000 if os.environ.get("VERCEL") == "1" else 19_000_000
        return render_template(
            "stamp.html",
            saved=saved,
            office_code=office_code,
            max_bytes=limit,
            today=datetime.now().strftime("%Y-%m-%d"),
        )

    @app.route("/stamp/<int:doc_id>/source")
    @login_required
    def stamp_source(doc_id):
        """The scan as it was uploaded, without the number."""
        doc, problem = scan_doc_or_none(doc_id)
        path = None if problem else scan_source_path(doc)
        if not path:
            abort(404)
        return send_file(path, mimetype="application/pdf")

    @app.route("/api/stamp/number")
    @login_required
    def stamp_number():
        """The number a scan would get, for the preview."""
        from offices import get_office_by_code
        from services.pdf_stamp import label_text

        doc, problem = scan_doc_or_none(request.args.get("doc_id", type=int))
        office_code = doc.office_code if doc else get_office_by_code(request.args.get("office"))["code"]
        if problem or not user_can_access_office(office_code):
            return jsonify(error=problem or "ليس لديك صلاحية على هذا القسم."), 403
        try:
            serial, code, _date, taken = number_for_scan(request.args, office_code, doc)
        except ValueError as e:
            return jsonify(error=str(e)), 400
        return jsonify(
            serial=serial,
            code=code,
            taken=taken,
            labels={s: label_text(code, office_code, s) for s in ("full", "code")},
        )

    @app.route("/api/stamp", methods=["POST"])
    @login_required
    def stamp_save():
        """Reserve the number, print it on the scan and save the result; also used to change a saved scan."""
        from offices import get_office_by_code
        from services.pdf_stamp import StampError, clean_options, label_text, stamp_pdf

        form = request.form
        doc, problem = scan_doc_or_none(form.get("doc_id", type=int))
        office_code = doc.office_code if doc else get_office_by_code(form.get("office"))["code"]
        if problem or not user_can_access_office(office_code):
            return jsonify(error=problem or "ليس لديك صلاحية على هذا القسم."), 403

        if doc:
            source = scan_source_path(doc)
            if not source:
                return jsonify(error="ملف المسح الأصلي غير متاح."), 404
        else:
            upload = request.files.get("pdf")
            source = upload.read() if upload else b""
            if b"%PDF-" not in source[:1024]:
                return jsonify(error="ارفع ملف PDF."), 400

        try:
            serial, code, date, taken = number_for_scan(form, office_code, doc)
        except ValueError as e:
            return jsonify(error=str(e)), 400
        if taken:
            return jsonify(
                error=f"الرقم {serial} مستخدم بالفعل في شهر {date.month:02d}-{date.year}. اختر رقماً آخر."
            ), 409

        opts = clean_options(form)
        tail = f"{datetime.now():%Y%m%d_%H%M%S}_{code.replace(' ', '_')}.pdf"
        pdf_name = f"Scan_{tail}"
        pdf_path = os.path.join(GENERATED_FOLDER, pdf_name)
        try:
            stamp_pdf(source, pdf_path, label_text(code, office_code, opts["label"]), opts)
        except StampError as e:
            return jsonify(error=str(e)), 400

        new_files = [(pdf_path, pdf_name)]
        if doc:
            source_name = scan_options(doc)["source"]
        else:
            source_name = f"ScanOriginal_{tail}"
            source_path = os.path.join(UPLOAD_FOLDER, source_name)
            with open(source_path, "wb") as f:
                f.write(source)
            new_files.append((source_path, source_name))

        warning = None
        if os.environ.get("ONEDRIVE_SHARE_URL"):
            from services.onedrive import upload_file_to_share

            if not all([upload_file_to_share(path, name, office_code=office_code) for path, name in new_files]):
                if (
                    os.environ.get("VERCEL") == "1"
                ):  # the server keeps no files: without OneDrive the scan would be lost
                    return jsonify(error="تعذر الحفظ على OneDrive، ولم يُحجز أي رقم. حاول مرة أخرى."), 502
                warning = "حُفظ الملف على هذا الجهاز، لكن تعذر رفعه إلى OneDrive."

        old_pdf = doc.generated_pdf_filename if doc else None
        if not doc:
            user = session.get("user", {})
            # only shown in the list, never used as a path, so an Arabic name is kept as it is
            shown_name = re.split(r"[\\/]", form.get("original_name") or "")[-1].strip()[-200:]
            doc = Document(
                filename=shown_name or "scan.pdf",
                office_code=office_code,
                doc_type="scanned",
                status="approved" if is_current_user_admin() else "pending",
                username=user.get("name", "Unknown"),
                email=user.get("email", ""),
            )
            db.session.add(doc)
        doc.serial_number, doc.full_code, doc.month, doc.year = serial, code, date.month, date.year
        doc.generated_pdf_filename = pdf_name
        doc.file_title = (form.get("title") or "").strip()[:255] or doc.filename.rsplit(".", 1)[0]
        for field in ("subject", "sender", "recipient"):
            setattr(doc, field, (form.get(field) or "").strip())
        doc.render_options = json.dumps(
            {"scan": {"source": source_name, "date": date.strftime("%Y-%m-%d"), "stamp": opts}}, ensure_ascii=False
        )
        db.session.commit()

        if old_pdf and old_pdf != pdf_name:
            try:
                os.remove(os.path.join(GENERATED_FOLDER, old_pdf))
            except OSError:
                pass
            if os.environ.get("ONEDRIVE_SHARE_URL"):
                from services.onedrive import delete_file_from_share

                delete_file_from_share(old_pdf, office_code=office_code)
        return jsonify(
            id=doc.id,
            code=code,
            approved=doc.status == "approved",
            warning=warning,
            view=url_for("view_pdf", doc_id=doc.id),
            download=url_for("download_pdf", doc_id=doc.id),
        )
