"""Writing, previewing, numbering, editing, approving and downloading letters."""

import io
import json
import logging
import os
import re
from datetime import datetime

from access import (
    admin_required,
    get_user_allowed_offices,
    is_current_user_admin,
    is_current_user_super_admin,
    login_required,
    user_can_access_office,
)
from config import ALLOWED_EXT, BASE_DIR, GENERATED_FOLDER, PREVIEWS_FOLDER, SYSTEM_TEMPLATE_FILENAME, UPLOAD_FOLDER
from flask import (
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from models import Contact, Document, db
from services import records
from services.numbering import build_full_code, get_next_serial
from services.word_editor import replace_placeholder
from werkzeug.utils import secure_filename

from routes.maintenance import cleanup_old_previews

logger = logging.getLogger(__name__)


def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXT


def compute_dashboard_form_hash(form_data):
    """
    Computes a deterministic MD5 hash of dashboard form fields to determine
    if the user made any changes in the dashboard after previewing in Word Online.
    """
    import hashlib

    action_type = form_data.get("action_type", "")
    recipient = form_data.get("recipient", "").strip()
    subject = form_data.get("subject", "").strip()
    holder_name = form_data.get("holder_name", "").strip()
    position = form_data.get("position", "").strip()
    full_body = form_data.get("full_body", "").strip()
    sender = form_data.get("sender", "").strip()
    is_internal = "1" if form_data.get("is_internal") == "1" else "0"
    manager_is_sender = "1" if form_data.get("manager_is_sender") == "1" else "0"
    raw_tables = form_data.get("tables_data") or form_data.get("table_data") or ""
    tables_clean = raw_tables.replace(" ", "").replace("\r", "").replace("\n", "")
    full_body_clean = full_body.replace("\r", "").replace("\n", "").strip()

    file_title = form_data.get("file_title", "").strip()
    layout = "|".join(
        form_data.get(k, "")
        for k in (
            "remove_header_table",
            "remove_signature",
            "table_values_align",
            "signer_name",
            "table_styles",
            "keep_office_codes",
            "signers",
            "main_signature",
            "add_qr",
            "qr_token",
        )
    )
    payload = f"{layout}|{action_type}|{file_title}|{recipient}|{subject}|{holder_name}|{position}|{full_body_clean}|{sender}|{is_internal}|{manager_is_sender}|{tables_clean}"
    return hashlib.md5(payload.encode("utf-8")).hexdigest()


def letter_fields_from_form(form):
    return {
        "recipient": form.get("recipient", ""),
        "subject": form.get("subject", ""),
        "holder_name": form.get("holder_name", ""),
        "position": form.get("position", ""),
        "sender": form.get("sender", ""),
        "full_body": form.get("full_body", ""),
        "is_internal": form.get("is_internal") == "1",
        "manager_is_sender": form.get("manager_is_sender") == "1",
    }


def letter_fields_from_doc(doc):
    return {
        "recipient": doc.recipient,
        "subject": doc.subject,
        "holder_name": doc.holder_name,
        "position": doc.position,
        "sender": doc.sender,
        "full_body": doc.generated_body,
        "is_internal": doc.is_internal,
        "manager_is_sender": doc.manager_is_sender,
    }


def attach_original(path, cover_for):
    """Put the forwarded letter behind its cover letter, in the same Word file.
    Returns a warning for the user when it could not be attached."""
    if not cover_for or not cover_for.get("attach"):
        return None
    source = db.session.get(Document, cover_for.get("id") or 0)
    try:
        if not source or not source.generated_filename:
            raise FileNotFoundError("original letter not found")
        source_path = os.path.join(GENERATED_FOLDER, source.generated_filename)
        if not os.path.exists(source_path) and os.environ.get("ONEDRIVE_SHARE_URL"):
            from services.onedrive import download_file_from_share

            download_file_from_share(source.generated_filename, source_path, office_code=source.office_code)
        from services.docx_attach import append_document

        append_document(path, source_path)
        return None
    except Exception:
        logger.exception("Could not attach document %s to its cover letter", cover_for.get("id"))
        return f"تعذر إرفاق الخطاب الأصلي ({cover_for.get('code', '')}) داخل الملف. أرفقه يدوياً."


def cover_for_from_form(form):
    """The letter a new cover letter forwards, if the user may open it."""
    source = db.session.get(Document, form.get("cover_for", type=int) or 0)
    if source and user_can_access_office(source.office_code):
        return {"id": source.id, "code": source.full_code, "attach": form.get("attach_original") == "1"}
    return None


def missing_letter_field(form):
    """Message for a required field left empty, or None. A free-form letter prints no subject."""
    if form.get("remove_header_table") != "1" and not form.get("subject", "").strip():
        return "الموضوع حقل إلزامي (Subject is required)."
    if (
        form.get("is_internal") == "1"
        and form.get("manager_is_sender") != "1"
        and form.get("remove_signature") != "1"
        and not form.get("signer_name", "").strip()
    ):
        return "اكتب اسم الموقّع للمراسلة الداخلية (Signer name is required for internal letters)."
    return None


def render_new_letter(office_code, prefill=None):
    """The new-document page. `prefill` loads a draft (fields, body) into the letter editor."""
    # Build preview code for the current moment
    now_preview = datetime.now()
    next_serial = get_next_serial(now_preview.month, now_preview.year, office_code=office_code)
    preview_code = build_full_code(next_serial, now_preview.month, now_preview.year, office_code=office_code)

    contacts = Contact.query.filter((Contact.office_code == office_code) | (Contact.office_code.is_(None))).all()
    contacts_data = [
        {"name": c.name, "type": c.type, "holder_name": c.holder_name, "position": c.position} for c in contacts
    ]

    import secrets

    from services.letter_builder import OPENING_SENTENCE

    return render_template(
        "index.html",
        qr_token=secrets.token_urlsafe(12),
        preview_code=preview_code,
        contacts=contacts_data,
        opening_sentence=OPENING_SENTENCE,
        prefill=prefill,
    )


def without_text():
    """For lists: the text of a letter may hold pictures of several MB and is not shown there."""
    from sqlalchemy.orm import defer

    return defer(Document.generated_body), defer(Document.raw_draft)


def suggest_addressee(office_code, wanted, excluded):
    """Most recent saved recipient whose position matches, e.g. the dean: (holder_name, position)."""
    for c in (
        Contact.query.filter(Contact.type == "recipient", Contact.holder_name.isnot(None))
        .filter((Contact.office_code == office_code) | (Contact.office_code.is_(None)))
        .order_by(Contact.id.desc())
    ):
        position = c.position or ""
        if c.holder_name.strip() and wanted in position and not any(x in position for x in excluded):
            return c.holder_name, position
    return "", ""


def register(app):
    @app.route("/", methods=["GET", "POST"])
    @login_required
    def index():
        """Upload page — user uploads a .docx template and gets a numbered document, or generates directly from default template."""
        from offices import get_current_office, set_current_office

        curr_office = get_current_office()
        office_code = curr_office["code"]
        if not user_can_access_office(office_code):
            allowed = get_user_allowed_offices()
            if allowed:
                set_current_office(allowed[0])
                curr_office = get_current_office()
                office_code = curr_office["code"]
            else:
                flash(f"You do not have access to department {office_code}.", "danger")
                return redirect(url_for("portal"))
        template_filename = curr_office["template"]

        if request.method == "POST":
            action_type = request.form.get("action_type", "upload")

            if action_type == "upload":
                file = request.files.get("docx_file")

                if not file or file.filename == "":
                    flash("Please select a Word document (.docx) to upload.", "warning")
                    return redirect(url_for("index"))

                if not allowed_file(file.filename):
                    flash("Only .docx files are accepted.", "danger")
                    return redirect(url_for("index"))

                file_title = request.form.get("file_title", "").strip()

                # Save uploaded file
                original_name = secure_filename(file.filename)
                upload_path = os.path.join(UPLOAD_FOLDER, original_name)
                file.save(upload_path)

            elif action_type == "direct_template":
                problem = missing_letter_field(request.form)
                if problem:
                    flash(problem, "warning")
                    return redirect(url_for("index"))
                file_title = request.form.get("file_title", "Direct Template Report").strip()
                upload_path = os.path.join(BASE_DIR, template_filename)
                original_name = template_filename

                if not os.path.exists(upload_path):
                    flash(f"Default template ({template_filename}) not found.", "danger")
                    return redirect(url_for("index"))
            elif action_type == "reserve":
                file_title = request.form.get("file_title", "Reserved Serial").strip()
                upload_path = os.path.join(BASE_DIR, template_filename)
                original_name = template_filename

                if not os.path.exists(upload_path):
                    flash(f"Default template ({template_filename}) not found.", "danger")
                    return redirect(url_for("index"))
            else:
                flash("Invalid action.", "danger")
                return redirect(url_for("index"))

            # Generate document number
            now = datetime.now()
            month, year = now.month, now.year
            serial = get_next_serial(month, year, office_code=office_code)
            full_code = build_full_code(serial, month, year, office_code=office_code)

            # Process Word document
            if action_type == "direct_template":
                timestamp = now.strftime("%Y%md_%H%M%S")
                generated_name = f"Direct_{timestamp}_{full_code.replace(' ', '_')}.docx"
            elif action_type == "reserve":
                timestamp = now.strftime("%Y%md_%H%M%S")
                generated_name = f"Reserved_{timestamp}_{full_code.replace(' ', '_')}.docx"
            else:
                generated_name = f"{full_code.replace(' ', '_')}.docx"

            generated_path = os.path.join(GENERATED_FOLDER, generated_name)

            used_preview_file = False
            try:
                if action_type == "upload":
                    use_preview = request.form.get("use_preview_file") == "1"
                    preview_filename = session.get("last_preview_filename")
                    if use_preview and preview_filename:
                        from services.onedrive import download_file_from_share

                        downloaded = download_file_from_share(preview_filename, generated_path, is_preview=True)
                        if downloaded and os.path.exists(generated_path) and os.path.getsize(generated_path) > 0:
                            used_preview_file = True
                        else:
                            local_prev = os.path.join(PREVIEWS_FOLDER, preview_filename)
                            if os.path.exists(local_prev) and os.path.getsize(local_prev) > 0:
                                import shutil

                                shutil.copyfile(local_prev, generated_path)
                                used_preview_file = True
                        if used_preview_file:
                            from services.word_editor import update_code_in_docx

                            last_code = session.get("last_preview_code")
                            if last_code and last_code != full_code:
                                update_code_in_docx(generated_path, last_code, full_code)
                            replace_placeholder(generated_path, generated_path, full_code)
                    if not used_preview_file:
                        replace_placeholder(upload_path, generated_path, full_code)

                elif action_type == "reserve":
                    from services.word_editor import process_reserve_document

                    process_reserve_document(upload_path, generated_path, full_code)

                elif action_type == "direct_template":
                    use_preview = request.form.get("use_preview_file") == "1"
                    preview_filename = session.get("last_preview_filename")
                    preview_hash = session.get("last_preview_hash")
                    current_hash = compute_dashboard_form_hash(request.form)

                    is_hash_matching = bool(
                        preview_hash
                        and (preview_hash == current_hash or request.form.get("preview_hash") == current_hash)
                    )
                    # Use preview file if requested or if preview exists and no changes made in dashboard after preview
                    should_use_preview = (
                        bool(preview_filename)
                        and (use_preview or is_hash_matching)
                        and (not preview_hash or is_hash_matching)
                    )

                    if should_use_preview:
                        from services.onedrive import download_file_from_share

                        downloaded = download_file_from_share(preview_filename, generated_path, is_preview=True)
                        if downloaded and os.path.exists(generated_path) and os.path.getsize(generated_path) > 0:
                            used_preview_file = True
                        else:
                            local_prev = os.path.join(PREVIEWS_FOLDER, preview_filename)
                            if os.path.exists(local_prev) and os.path.getsize(local_prev) > 0:
                                import shutil

                                shutil.copyfile(local_prev, generated_path)
                                used_preview_file = True

                        if used_preview_file:
                            from services.word_editor import update_code_in_docx

                            last_code = session.get("last_preview_code")
                            if last_code and last_code != full_code:
                                update_code_in_docx(generated_path, last_code, full_code)
                            replace_placeholder(generated_path, generated_path, full_code)
                            print(
                                f"[Preview Used] Using edited preview file {preview_filename} as final for {full_code}"
                            )

                    if not used_preview_file:
                        from services.letter_builder import build_letter, options_from_form

                        # Parse and save uploaded images
                        image_paths = []
                        temp_image_files = []
                        images = request.files.getlist("images")
                        if images:
                            import uuid

                            for img in images:
                                if img and img.filename:
                                    ext = img.filename.rsplit(".", 1)[-1].lower() if "." in img.filename else "png"
                                    temp_path = os.path.join(UPLOAD_FOLDER, f"temp_{uuid.uuid4().hex}.{ext}")
                                    img.save(temp_path)
                                    temp_image_files.append(temp_path)
                                    image_paths.append(temp_path)
                                else:
                                    image_paths.append(None)

                        # Parse image_sizes (default 1x1 inch)
                        image_sizes = []
                        raw_sizes = request.form.get("image_sizes")
                        if raw_sizes:
                            try:
                                image_sizes = json.loads(raw_sizes)
                            except Exception:
                                image_sizes = []
                        if not image_sizes:
                            widths = request.form.getlist("image_widths")
                            heights = request.form.getlist("image_heights")
                            for w, h in zip(widths, heights):
                                try:
                                    image_sizes.append({"width": float(w or 1.0), "height": float(h or 1.0)})
                                except Exception:
                                    image_sizes.append({"width": 1.0, "height": 1.0})

                        build_letter(
                            upload_path,
                            generated_path,
                            full_code,
                            curr_office,
                            letter_fields_from_form(request.form),
                            options_from_form(request.form),
                            image_paths=image_paths,
                            image_sizes=image_sizes,
                        )
                        warning = attach_original(generated_path, cover_for_from_form(request.form))
                        if warning:
                            flash(warning, "warning")

                        # Cleanup temp image files
                        for p in temp_image_files:
                            if os.path.exists(p):
                                try:
                                    os.remove(p)
                                except Exception:
                                    pass

                # Attempt PDF generation
                from services.pdf_converter import convert_docx_to_pdf

                generated_pdf_name = generated_name.replace(".docx", ".pdf")
                generated_pdf_path = os.path.join(GENERATED_FOLDER, generated_pdf_name)
                pdf_success = convert_docx_to_pdf(generated_path, generated_pdf_path)
                if not pdf_success:
                    generated_pdf_name = None
            except Exception as e:
                flash(f"Error processing document: {e}", "danger")
                return redirect(url_for("index"))

            user_data = session.get("user", {})
            user_email = user_data.get("email", "")
            is_admin = is_current_user_admin()

            status = "approved" if is_admin else "pending"
            if action_type == "reserve":
                status = "pending"

            if generated_name:
                # Upload to OneDrive using the onedrive service
                from services.onedrive import upload_file_to_share

                if os.environ.get("ONEDRIVE_SHARE_URL"):
                    success = upload_file_to_share(generated_path, generated_name, office_code=office_code)
                    if generated_pdf_name:
                        upload_file_to_share(generated_pdf_path, generated_pdf_name, office_code=office_code)

                    # Cleanup preview
                    old_preview = session.pop("last_preview_filename", None)
                    if not old_preview and user_email:
                        old_preview = f"Preview_{secure_filename(user_email.split('@')[0])}.docx"
                    if old_preview:
                        local_preview = os.path.join(PREVIEWS_FOLDER, old_preview)
                        if os.path.exists(local_preview):
                            try:
                                os.remove(local_preview)
                            except Exception:
                                pass
                        from services.onedrive import delete_file_from_share

                        delete_file_from_share(old_preview, is_preview=True, office_code=office_code)

                    if success:
                        if status == "approved":
                            flash("Document generated and successfully uploaded to OneDrive!", "success")
                        else:
                            flash("Document generated and uploaded to OneDrive. Pending admin approval.", "info")
                    else:
                        import services.onedrive as od

                        if status == "approved":
                            flash(
                                f"Document generated locally, but OneDrive upload failed. Error: {od.LAST_ERROR}",
                                "danger",
                            )
                        else:
                            flash(f"Document pending, but OneDrive upload failed. Error: {od.LAST_ERROR}", "danger")
                else:
                    if status == "approved":
                        flash("Document generated locally. (OneDrive upload not configured.)", "info")
                    else:
                        flash("Document uploaded successfully. It is pending admin approval.", "info")

            # Save record to database
            doc = Document(
                serial_number=serial,
                full_code=full_code,
                month=month,
                year=year,
                filename=original_name,
                file_title=file_title,
                generated_filename=generated_name,
                generated_pdf_filename=generated_pdf_name,
                username=user_data.get("name", "Unknown"),
                email=user_email,
                status=status,
                office_code=office_code,
            )

            if action_type == "direct_template":
                doc.doc_type = "direct"
                doc.sender = request.form.get("sender", "")
                doc.recipient = request.form.get("recipient", "")
                doc.subject = request.form.get("subject", "")
                doc.holder_name = request.form.get("holder_name", "")
                doc.position = request.form.get("position", "")
                doc.is_internal = request.form.get("is_internal") == "1"
                doc.manager_is_sender = request.form.get("manager_is_sender") == "1"
                doc.generated_body = request.form.get("full_body", "")
                from services.letter_builder import options_from_form

                options = options_from_form(request.form)
                cover_for = cover_for_from_form(request.form)
                if cover_for:
                    options["cover_for"] = cover_for
                doc.render_options = json.dumps(options, ensure_ascii=False)
                if request.form.get("ai_model"):
                    doc.ai_model = request.form["ai_model"][:100]
                    doc.raw_draft = request.form.get("ai_prompt", "")

                # Auto-save contact info
                if doc.recipient:
                    existing_rec = Contact.query.filter_by(
                        name=doc.recipient, type="recipient", office_code=office_code
                    ).first()
                    if existing_rec:
                        if doc.holder_name:
                            existing_rec.holder_name = doc.holder_name
                        if doc.position:
                            existing_rec.position = doc.position
                    else:
                        new_rec = Contact(
                            name=doc.recipient,
                            type="recipient",
                            holder_name=doc.holder_name,
                            position=doc.position,
                            office_code=office_code,
                        )
                        db.session.add(new_rec)

                if doc.sender:
                    existing_sender = Contact.query.filter_by(
                        name=doc.sender, type="sender", office_code=office_code
                    ).first()
                    if not existing_sender:
                        new_sender = Contact(name=doc.sender, type="sender", office_code=office_code)
                        db.session.add(new_sender)
            elif action_type == "reserve":
                doc.doc_type = "reserved"

            # Store the direct SharePoint Word Online URL
            if generated_name:
                try:
                    from services.onedrive import get_word_online_url

                    doc.sharepoint_url = get_word_online_url(generated_name)
                except Exception:
                    pass

            db.session.add(doc)
            db.session.flush()
            records.remember_qr(doc)
            records.link_reply(request.form, doc)
            db.session.commit()

            if status == "approved":
                flash(f"Document number <strong>{full_code}</strong> generated successfully!", "success")
                return redirect(url_for("documents", auto_download=doc.id))
            return redirect(url_for("documents"))

        return render_new_letter(office_code)

    @app.route("/documents")
    @login_required
    def documents():
        """Documents history page — list all processed documents for permitted departments."""
        from offices import get_current_office

        curr_office = get_current_office()
        is_admin = is_current_user_admin()
        is_super = is_current_user_super_admin()
        allowed_offices = get_user_allowed_offices()

        selected_office = request.args.get("office", curr_office["code"])

        # Enforce department access permissions
        if not is_super:
            if selected_office and selected_office.upper() != "ALL":
                if selected_office.upper() not in allowed_offices:
                    selected_office = allowed_offices[0]
            else:
                if len(allowed_offices) == 1:
                    selected_office = allowed_offices[0]

        query = Document.query
        if selected_office and selected_office.upper() != "ALL":
            sel = selected_office.upper()
            search_codes = ["CSED", "HUEED"] if sel in ("CSED", "HUEED") else [sel]
            query = query.filter(Document.office_code.in_(search_codes))
        elif not is_super:
            effective_allowed = list(allowed_offices)
            if "CSED" in effective_allowed and "HUEED" not in effective_allowed:
                effective_allowed.append("HUEED")
            query = query.filter(Document.office_code.in_(effective_allowed))

        all_docs = query.options(*without_text()).order_by(Document.created_at.desc()).all()
        from services.letter_builder import load_options

        cover_for = {
            d.id: o["cover_for"]
            for d in all_docs
            if d.render_options
            for o in [load_options(d) or {}]
            if o.get("cover_for")
        }
        with_text = {
            i for (i,) in query.with_entities(Document.id).filter(db.func.coalesce(Document.generated_body, "") != "")
        }
        return render_template(
            "documents.html",
            with_text=with_text,
            documents=all_docs,
            cover_for=cover_for,
            now=datetime.now(),
            is_admin=is_admin,
            is_super_admin=is_super,
            selected_office=selected_office,
            allowed_offices=allowed_offices,
        )

    @app.route("/download/<int:doc_id>")
    @login_required
    def download(doc_id):
        """Download the generated (numbered) document."""
        doc = Document.query.get_or_404(doc_id)
        if not user_can_access_office(doc.office_code):
            flash("ليس لديك صلاحية للوصول إلى هذا المستند / Permission denied.", "danger")
            return redirect(url_for("documents"))

        if not doc.generated_filename:
            abort(404)

        local_path = os.path.join(GENERATED_FOLDER, doc.generated_filename)
        if os.environ.get("ONEDRIVE_SHARE_URL"):
            from services.onedrive import download_file_from_share

            temp_dl = local_path + ".tmp"
            if download_file_from_share(doc.generated_filename, temp_dl):
                if os.path.exists(temp_dl) and os.path.getsize(temp_dl) > 0:
                    import shutil

                    shutil.move(temp_dl, local_path)
                elif os.path.exists(temp_dl):
                    try:
                        os.remove(temp_dl)
                    except OSError:
                        pass

        if not os.path.exists(local_path):
            abort(404)

        return send_from_directory(
            GENERATED_FOLDER, doc.generated_filename, as_attachment=True, download_name=doc.generated_filename
        )

    @app.route("/download_pdf/<int:doc_id>")
    @login_required
    def download_pdf(doc_id):
        """Download the generated PDF document."""
        doc = Document.query.get_or_404(doc_id)
        if not user_can_access_office(doc.office_code):
            flash("ليس لديك صلاحية للوصول إلى هذا المستند / Permission denied.", "danger")
            return redirect(url_for("documents"))

        if not doc.generated_pdf_filename:
            flash("No PDF file available for this document.", "warning")
            return redirect(url_for("documents"))

        local_path = os.path.join(GENERATED_FOLDER, doc.generated_pdf_filename)
        if os.environ.get("ONEDRIVE_SHARE_URL"):
            from services.onedrive import download_file_from_share

            temp_pdf = local_path + ".tmp"
            if download_file_from_share(doc.generated_pdf_filename, temp_pdf):
                if os.path.exists(temp_pdf) and os.path.getsize(temp_pdf) > 0:
                    import shutil

                    shutil.move(temp_pdf, local_path)
                elif os.path.exists(temp_pdf):
                    try:
                        os.remove(temp_pdf)
                    except OSError:
                        pass

        if not os.path.exists(local_path):
            flash("File could not be found locally or on OneDrive.", "danger")
            return redirect(url_for("documents"))

        return send_from_directory(
            GENERATED_FOLDER, doc.generated_pdf_filename, as_attachment=True, download_name=doc.generated_pdf_filename
        )

    @app.route("/view_pdf/<int:doc_id>")
    @login_required
    def view_pdf(doc_id):
        """View the generated PDF document inline."""
        doc = Document.query.get_or_404(doc_id)
        if not user_can_access_office(doc.office_code):
            flash("ليس لديك صلاحية للوصول إلى هذا المستند / Permission denied.", "danger")
            return redirect(url_for("documents"))

        if not doc.generated_pdf_filename:
            flash("No PDF file available for this document.", "warning")
            return redirect(url_for("documents"))

        local_path = os.path.join(GENERATED_FOLDER, doc.generated_pdf_filename)
        if not os.path.exists(local_path):
            from services.onedrive import download_file_from_share

            if os.environ.get("ONEDRIVE_SHARE_URL"):
                download_file_from_share(doc.generated_pdf_filename, local_path)

        if not os.path.exists(local_path):
            flash("File could not be found locally or on OneDrive.", "danger")
            return redirect(url_for("documents"))

        return send_from_directory(GENERATED_FOLDER, doc.generated_pdf_filename, as_attachment=False)

    @app.route("/view_word/<int:doc_id>")
    @login_required
    def view_word_online(doc_id):
        """Redirect to Word Online to view the document."""
        doc = Document.query.get_or_404(doc_id)
        if not user_can_access_office(doc.office_code):
            flash("ليس لديك صلاحية للوصول إلى هذا المستند / Permission denied.", "danger")
            return redirect(url_for("documents"))
        if doc.sharepoint_url:
            return redirect(doc.sharepoint_url)
        if not doc.generated_filename:
            flash("No Word file available.", "warning")
            return redirect(url_for("documents"))

        from services.onedrive import get_word_online_url

        return redirect(get_word_online_url(doc.generated_filename))

    @app.route("/preview_document", methods=["POST"])
    @login_required
    def preview_document():
        action_type = request.form.get("action_type")

        from flask import jsonify
        from offices import get_current_office
        from services.onedrive import get_word_online_url, upload_file_to_share
        from services.word_editor import replace_placeholder

        curr_office = get_current_office()
        office_code = curr_office["code"]
        template_filename = curr_office["template"]

        # render_mode=inline: build the real .docx and return it to the browser for the
        # live on-page preview (no OneDrive upload, no session changes).
        inline_mode = request.form.get("render_mode") == "inline"

        # Run cleanup of any stale preview files from prior days
        if not inline_mode:
            cleanup_old_previews()

        now = datetime.now()
        serial = get_next_serial(now.month, now.year, office_code=office_code)
        full_code = build_full_code(serial, now.month, now.year, office_code=office_code)

        user_email = session.get("user", {}).get("email", "user")
        username = secure_filename(user_email.split("@")[0]) or "user"
        gen_name = f"Preview_{username}.docx"
        if inline_mode:
            import uuid as _uuid

            temp_docx_path = os.path.join(PREVIEWS_FOLDER, f"Live_{username}_{_uuid.uuid4().hex[:8]}.docx")
        else:
            temp_docx_path = os.path.join(PREVIEWS_FOLDER, gen_name)

        try:
            if action_type == "upload":
                file = request.files.get("document") or request.files.get("docx_file")
                if not file or file.filename == "":
                    return jsonify({"success": False, "error": "No file uploaded"}), 400

                upload_path = os.path.join(PREVIEWS_FOLDER, f"upload_{gen_name}")
                file.save(upload_path)
                replace_placeholder(upload_path, temp_docx_path, full_code)
                try:
                    os.remove(upload_path)
                except Exception:
                    pass

            elif action_type == "direct_template":
                upload_path = os.path.join(BASE_DIR, template_filename)
                if not os.path.exists(upload_path):
                    return jsonify({"success": False, "error": "Template not found"}), 404

                from services.letter_builder import build_letter, options_from_form

                # Parse and save uploaded images for preview
                image_paths = []
                temp_image_files = []
                images = request.files.getlist("images")
                if images:
                    import uuid

                    for img in images:
                        if img and img.filename:
                            ext = img.filename.rsplit(".", 1)[-1].lower() if "." in img.filename else "png"
                            temp_path = os.path.join(PREVIEWS_FOLDER, f"prev_img_{uuid.uuid4().hex}.{ext}")
                            img.save(temp_path)
                            temp_image_files.append(temp_path)
                            image_paths.append(temp_path)
                        else:
                            image_paths.append(None)

                # Parse image_sizes for preview (default 1x1 inch)
                image_sizes = []
                raw_sizes = request.form.get("image_sizes")
                if raw_sizes:
                    try:
                        image_sizes = json.loads(raw_sizes)
                    except Exception:
                        image_sizes = []
                if not image_sizes:
                    widths = request.form.getlist("image_widths")
                    heights = request.form.getlist("image_heights")
                    for w, h in zip(widths, heights):
                        try:
                            image_sizes.append({"width": float(w or 1.0), "height": float(h or 1.0)})
                        except Exception:
                            image_sizes.append({"width": 1.0, "height": 1.0})

                build_letter(
                    upload_path,
                    temp_docx_path,
                    full_code,
                    curr_office,
                    letter_fields_from_form(request.form),
                    options_from_form(request.form),
                    image_paths=image_paths,
                    image_sizes=image_sizes,
                    mark=inline_mode,
                )
                attach_original(temp_docx_path, cover_for_from_form(request.form))

                # Cleanup temp image files used for preview
                for p in temp_image_files:
                    if os.path.exists(p):
                        try:
                            os.remove(p)
                        except Exception:
                            pass
            else:
                return jsonify({"success": False, "error": "Invalid action type"}), 400

            if inline_mode:
                with open(temp_docx_path, "rb") as fh:
                    data = io.BytesIO(fh.read())
                try:
                    os.remove(temp_docx_path)
                except Exception:
                    pass
                resp = send_file(
                    data,
                    mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    as_attachment=False,
                    download_name="live_preview.docx",
                )
                resp.headers["Cache-Control"] = "no-store"
                return resp

            # Upload the temporary preview doc to OneDrive previews folder
            if os.environ.get("ONEDRIVE_PREVIEW_SHARE_URL") or os.environ.get("ONEDRIVE_SHARE_URL"):
                success = upload_file_to_share(temp_docx_path, gen_name, is_preview=True, office_code=office_code)
                if success:
                    form_hash = compute_dashboard_form_hash(request.form)
                    session["last_preview_filename"] = gen_name
                    session["last_preview_hash"] = form_hash
                    session["last_preview_code"] = full_code
                    session.modified = True

                    url = get_word_online_url(gen_name, is_preview=True, office_code=office_code)
                    return jsonify(
                        {"success": True, "word_online_url": url, "preview_filename": gen_name, "form_hash": form_hash}
                    )
                else:
                    import services.onedrive as od

                    return jsonify(
                        {"success": False, "error": f"Failed to upload preview to OneDrive. {od.LAST_ERROR}"}
                    )
            else:
                return jsonify(
                    {"success": False, "error": "OneDrive is not configured. Cannot preview in Word Online."}
                )

        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route("/extract_text", methods=["POST"])
    @login_required
    def extract_text():
        file = request.files.get("docx_file")
        if not file or not allowed_file(file.filename):
            return jsonify({"success": False, "error": "Invalid file"}), 400

        try:
            from offices import get_current_office
            from services.word_editor import extract_document_details

            curr_office = get_current_office()
            default_sender = curr_office.get("manager_title", "")
            user_email = session.get("user", {}).get("email", "")

            fields, tables_data = extract_document_details(file, user_email=user_email, default_sender=default_sender)
            body_content = fields.get("full_body_html") or fields.get("full_body") or ""

            return jsonify({"success": True, "text": body_content, "fields": fields, "tables_data": tables_data})
        except Exception as e:
            logger.exception("Error extracting text from docx")
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route("/upload_reserved/<int:doc_id>", methods=["POST"])
    @login_required
    def upload_reserved(doc_id):
        """Upload finalized document for a reserved serial."""
        doc = Document.query.get_or_404(doc_id)

        if doc.doc_type != "reserved":
            flash("This document is not eligible for this action.", "danger")
            return redirect(url_for("documents"))

        file = request.files.get("docx_file")
        if not file or file.filename == "":
            flash("Please select a Word document to upload.", "warning")
            return redirect(url_for("documents"))

        if not allowed_file(file.filename):
            flash("Only .docx files are accepted.", "danger")
            return redirect(url_for("documents"))

        try:
            now = datetime.now()
            timestamp = now.strftime("%Y%md_%H%M%S")
            original_name = secure_filename(file.filename)
            generated_name = f"Final_{timestamp}_{doc.full_code.replace(' ', '_')}.docx"

            generated_path = os.path.join(GENERATED_FOLDER, generated_name)
            file.save(generated_path)

            from services.pdf_converter import convert_docx_to_pdf

            generated_pdf_name = generated_name.replace(".docx", ".pdf")
            generated_pdf_path = os.path.join(GENERATED_FOLDER, generated_pdf_name)
            pdf_success = convert_docx_to_pdf(generated_path, generated_pdf_path)
            if not pdf_success:
                generated_pdf_name = None

            doc.filename = original_name
            doc.generated_filename = generated_name
            doc.generated_pdf_filename = generated_pdf_name

            is_admin = is_current_user_admin()
            status = "approved" if is_admin else "pending"

            if status == "approved":
                from services.onedrive import upload_file_to_share

                if os.environ.get("ONEDRIVE_SHARE_URL"):
                    upload_file_to_share(generated_path, generated_name, office_code=doc.office_code)
                    if generated_pdf_name:
                        upload_file_to_share(generated_pdf_path, generated_pdf_name, office_code=doc.office_code)

            doc.status = status
            db.session.commit()

            if status == "approved":
                flash("Final document uploaded and approved!", "success")
            else:
                flash("Final document uploaded successfully. It is pending admin approval.", "info")

        except Exception as e:
            flash(f"Error processing finalized document: {e}", "danger")

        return redirect(url_for("documents"))

    @app.route("/edit/<int:doc_id>", methods=["GET", "POST"])
    @login_required
    def edit(doc_id):
        """Edit a document's details, content, serial number, and regenerate it."""
        doc = Document.query.get_or_404(doc_id)
        if not user_can_access_office(doc.office_code):
            flash("You do not have permission to modify this document.", "danger")
            return redirect(url_for("documents"))

        if doc.doc_type == "scanned":  # a scan has no Word file to rebuild: it has its own page
            return redirect(url_for("stamp", doc_id=doc.id))
        if doc.doc_type == "council":  # minutes are rebuilt from their meeting
            return redirect(url_for("council_of_document", doc_id=doc.id))

        doc_office = getattr(doc, "office_code", None) or "ESSIC"
        from offices import get_office_by_code

        office_cfg = get_office_by_code(doc_office)

        from services.letter_builder import build_letter, load_options, options_from_form, with_opening

        is_letter = doc.doc_type in ("direct", "letter", "request")
        saved_options = load_options(doc)

        if request.method == "POST":
            problem = missing_letter_field(request.form) if is_letter else None
            if problem:
                flash(problem, "warning")
                return redirect(url_for("edit", doc_id=doc_id))
            try:
                new_serial = int(request.form["serial_number"])
                if new_serial < 1:
                    raise ValueError
            except (ValueError, KeyError):
                flash("Serial number must be a positive integer.", "danger")
                return redirect(url_for("edit", doc_id=doc_id))

            # Check serial uniqueness if changed
            if new_serial != doc.serial_number:
                from services.numbering import serial_taken

                if serial_taken(new_serial, doc.month, doc.year, doc_office, exclude_id=doc.id):
                    flash(
                        f"Serial number {new_serial} is already used for this month in {doc_office} (or belongs to a letter in the recycle bin). Please choose another.",
                        "danger",
                    )
                    return redirect(url_for("edit", doc_id=doc_id))

            # Regenerate full code with new serial
            # A dated number ("No. 8 ENG.CSED 31-10-2026") keeps its own day, whatever day it is edited on
            dated = re.search(r"\b(\d{2})-\d{2}-\d{4}$", doc.full_code or "")
            new_full_code = build_full_code(
                new_serial, doc.month, doc.year, office_code=doc_office, day=int(dated.group(1)) if dated else None
            )

            # Update metadata fields
            if "file_title" in request.form:
                new_title = request.form.get("file_title", "").strip()
                if new_title:
                    doc.file_title = new_title

            doc.recipient = request.form.get("recipient", doc.recipient or "").strip()
            doc.subject = request.form.get("subject", doc.subject or "").strip()
            doc.holder_name = request.form.get("holder_name", doc.holder_name or "").strip()
            doc.position = request.form.get("position", doc.position or "").strip()
            doc.sender = request.form.get("sender", doc.sender or "").strip()
            doc.is_internal = request.form.get("is_internal") == "1"
            doc.manager_is_sender = request.form.get("manager_is_sender") == "1"

            full_body = request.form.get("full_body")
            if full_body is not None:
                doc.generated_body = full_body

            # Check if user uploaded a replacement .docx file
            replacement_file = request.files.get("docx_file")
            if replacement_file and replacement_file.filename and allowed_file(replacement_file.filename):
                new_orig_name = secure_filename(replacement_file.filename)
                new_orig_path = os.path.join(UPLOAD_FOLDER, new_orig_name)
                replacement_file.save(new_orig_path)
                doc.filename = new_orig_name

            # Locate base uploaded file or template
            upload_path = os.path.join(UPLOAD_FOLDER, doc.filename)
            fallback_template = office_cfg.get("template", SYSTEM_TEMPLATE_FILENAME)

            if not os.path.exists(upload_path):
                base_path = os.path.join(BASE_DIR, doc.filename)
                if os.path.exists(base_path):
                    upload_path = base_path
                else:
                    upload_path = os.path.join(BASE_DIR, fallback_template)

            if not os.path.exists(upload_path):
                flash("Original template or uploaded file not found. Cannot regenerate document.", "danger")
                return redirect(url_for("documents"))

            old_generated_filename = doc.generated_filename
            old_generated_pdf_filename = doc.generated_pdf_filename

            stem = doc.filename.rsplit(".", 1)[0]
            new_generated_name = f"{stem}__{new_full_code.replace(' ', '_')}.docx"
            new_generated_path = os.path.join(GENERATED_FOLDER, new_generated_name)

            try:
                # Check if this document uses template replacement (direct, letter, request, or has body)
                is_template_based = doc.doc_type in ["direct", "letter", "request"] or bool(doc.generated_body)

                if is_template_based:
                    options = options_from_form(request.form, stored=saved_options)
                    doc.render_options = json.dumps(options, ensure_ascii=False)

                    if doc.doc_type in ["direct", "letter", "request"]:
                        tmpl_path = os.path.join(BASE_DIR, fallback_template)
                        if not os.path.exists(tmpl_path):
                            tmpl_path = upload_path
                    else:
                        tmpl_path = upload_path

                    build_letter(
                        tmpl_path, new_generated_path, new_full_code, office_cfg, letter_fields_from_doc(doc), options
                    )
                    warning = attach_original(new_generated_path, options.get("cover_for"))
                    if warning:
                        flash(warning, "warning")
                else:
                    from services.word_editor import replace_placeholder, update_code_in_docx

                    replace_placeholder(upload_path, new_generated_path, new_full_code)
                    if doc.full_code and doc.full_code != new_full_code:
                        update_code_in_docx(new_generated_path, doc.full_code, new_full_code)

                # Sync changes back to the original file in UPLOAD_FOLDER so it reflects the edits
                if os.path.exists(upload_path) and upload_path.startswith(UPLOAD_FOLDER):
                    import shutil

                    shutil.copyfile(new_generated_path, upload_path)

                # Convert to PDF
                from services.pdf_converter import convert_docx_to_pdf

                new_generated_pdf_name = new_generated_name.replace(".docx", ".pdf")
                new_generated_pdf_path = os.path.join(GENERATED_FOLDER, new_generated_pdf_name)
                pdf_success = convert_docx_to_pdf(new_generated_path, new_generated_pdf_path)
                new_pdf_file = new_generated_pdf_name if pdf_success else None

            except Exception as e:
                logger.exception("Error regenerating document in edit")
                flash(f"Error regenerating document: {e}", "danger")
                return redirect(url_for("documents"))

            # Clean up old local generated files if name changed
            if old_generated_filename and old_generated_filename != new_generated_name:
                old_path = os.path.join(GENERATED_FOLDER, old_generated_filename)
                if os.path.exists(old_path):
                    try:
                        os.remove(old_path)
                    except OSError:
                        pass

            if old_generated_pdf_filename and old_generated_pdf_filename != new_pdf_file:
                old_pdf_path = os.path.join(GENERATED_FOLDER, old_generated_pdf_filename)
                if os.path.exists(old_pdf_path):
                    try:
                        os.remove(old_pdf_path)
                    except OSError:
                        pass

            records.remember_qr(doc)
            doc.serial_number = new_serial
            doc.full_code = new_full_code
            doc.generated_filename = new_generated_name
            doc.generated_pdf_filename = new_pdf_file

            from services.onedrive import delete_file_from_share, get_word_online_url, upload_file_to_share

            try:
                doc.sharepoint_url = get_word_online_url(new_generated_name, office_code=doc.office_code)
            except Exception:
                pass

            db.session.commit()

            # Sync to OneDrive
            if os.environ.get("ONEDRIVE_SHARE_URL"):
                if old_generated_filename and old_generated_filename != new_generated_name:
                    try:
                        delete_file_from_share(old_generated_filename, office_code=doc.office_code)
                    except Exception:
                        pass
                if old_generated_pdf_filename and old_generated_pdf_filename != new_pdf_file:
                    try:
                        delete_file_from_share(old_generated_pdf_filename, office_code=doc.office_code)
                    except Exception:
                        pass

                up_ok = upload_file_to_share(new_generated_path, new_generated_name, office_code=doc.office_code)
                if not up_ok:
                    from services.onedrive import LAST_ERROR

                    if LAST_ERROR:
                        flash(f"تنبيه المزامنة مع OneDrive: {LAST_ERROR}", "warning")
                if new_pdf_file and os.path.exists(new_generated_pdf_path):
                    upload_file_to_share(new_generated_pdf_path, new_pdf_file, office_code=doc.office_code)

            flash(f"تم تحديث المستند بنجاح: <strong>{new_full_code}</strong>", "success")
            return redirect(url_for("documents"))

        # GET request: prefill details if empty and uploaded docx exists
        if not doc.generated_body:
            upload_path = os.path.join(UPLOAD_FOLDER, doc.filename)
            if os.path.exists(upload_path):
                try:
                    from services.word_editor import extract_document_details

                    fields, _ = extract_document_details(
                        upload_path, default_sender=office_cfg.get("manager_title", "")
                    )
                    if fields:
                        if not doc.recipient and fields.get("recipient"):
                            doc.recipient = fields.get("recipient")
                        if not doc.subject and fields.get("subject"):
                            doc.subject = fields.get("subject")
                        if not doc.holder_name and fields.get("holder_name"):
                            doc.holder_name = fields.get("holder_name")
                        if not doc.position and fields.get("position"):
                            doc.position = fields.get("position")
                        if not doc.sender and fields.get("sender"):
                            doc.sender = fields.get("sender")
                        extracted_body = fields.get("full_body_html") or fields.get("full_body")
                        if extracted_body:
                            doc.generated_body = extracted_body
                except Exception as e:
                    logger.warning(f"Could not extract details for edit: {e}")

        body = doc.generated_body or ""
        if is_letter and saved_options is None and doc_office == "CSED":
            # Older Vice Dean letters took the opening sentence from the template; it now lives in the text
            body = with_opening(body)
        import secrets

        return render_template(
            "edit.html",
            doc=doc,
            is_letter=is_letter,
            letter_body=body,
            options=saved_options or {},
            qr_token=(saved_options or {}).get("qr_token") or secrets.token_urlsafe(12),
        )

    @app.route("/edit/<int:doc_id>/preview", methods=["POST"])
    @login_required
    def edit_preview(doc_id):
        """The Word file as the edit page would save it. Nothing is saved."""
        from offices import get_office_by_code
        from services.letter_builder import build_letter, load_options, options_from_form

        doc = db.get_or_404(Document, doc_id)
        if not user_can_access_office(doc.office_code):
            abort(403)
        if doc.doc_type not in ("direct", "letter", "request"):
            abort(404)
        office = get_office_by_code(doc.office_code or "ESSIC")
        out = io.BytesIO()
        build_letter(
            os.path.join(BASE_DIR, office["template"]),
            out,
            doc.full_code,
            office,
            letter_fields_from_form(request.form),
            options_from_form(request.form, stored=load_options(doc)),
            mark=True,
        )
        out.seek(0)
        response = send_file(
            out,
            mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            download_name="preview.docx",
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.route("/delete/<int:doc_id>", methods=["POST"])
    @login_required
    def delete(doc_id):
        """Move a document to the recycle bin; its files and its number are kept."""
        doc = Document.query.get(doc_id)
        if not doc:
            flash("المستند تم حذفه بالفعل أو غير موجود.", "info")
            return redirect(url_for("documents"))

        if not user_can_access_office(doc.office_code):
            flash("You do not have permission to delete this document.", "danger")
            return redirect(url_for("documents"))

        full_code = doc.full_code
        records.move_to_trash(doc)
        db.session.commit()

        flash(f"نُقل المستند {full_code} إلى سلة المحذوفات، ويمكن استعادته منها.", "info")
        return redirect(url_for("documents"))

    @app.route("/approve/<int:doc_id>", methods=["POST"])
    @login_required
    @admin_required
    def approve(doc_id):
        """Approve a pending document and upload to OneDrive."""

        doc = Document.query.get_or_404(doc_id)
        user_email = session.get("user", {}).get("email", "")
        if not user_can_access_office(doc.office_code, user_email):
            flash(f"You do not have permission to approve documents for department {doc.office_code}.", "danger")
            return redirect(url_for("documents"))

        if doc.status == "approved":
            flash("Document is already approved.", "info")
            return redirect(url_for("documents"))

        doc.status = "approved"

        # If the document is missing a PDF, try to generate one now
        if doc.generated_filename and not doc.generated_pdf_filename:
            generated_path = os.path.join(GENERATED_FOLDER, doc.generated_filename)
            if os.path.exists(generated_path):
                from services.pdf_converter import convert_docx_to_pdf

                pdf_name = doc.generated_filename.replace(".docx", ".pdf")
                pdf_path = os.path.join(GENERATED_FOLDER, pdf_name)
                if convert_docx_to_pdf(generated_path, pdf_path):
                    doc.generated_pdf_filename = pdf_name

        # Trigger OneDrive upload
        if doc.generated_filename:
            generated_path = os.path.join(GENERATED_FOLDER, doc.generated_filename)
            from services.onedrive import upload_file_to_share

            if os.environ.get("ONEDRIVE_SHARE_URL") and os.path.exists(generated_path):
                success = upload_file_to_share(generated_path, doc.generated_filename, office_code=doc.office_code)
                # Also upload the PDF if available
                if doc.generated_pdf_filename:
                    pdf_path = os.path.join(GENERATED_FOLDER, doc.generated_pdf_filename)
                    if os.path.exists(pdf_path):
                        upload_file_to_share(pdf_path, doc.generated_pdf_filename, office_code=doc.office_code)
                if success:
                    flash(f"Document {doc.full_code} approved and uploaded to OneDrive!", "success")
                else:
                    import services.onedrive as od

                    flash(
                        f"Document {doc.full_code} approved, but OneDrive upload failed. Error: {od.LAST_ERROR}",
                        "warning",
                    )
            else:
                flash(f"Document {doc.full_code} approved (OneDrive not configured or file missing).", "success")
        else:
            flash(f"Document {doc.full_code} approved.", "success")

        db.session.commit()
        return redirect(url_for("documents"))

    @app.route("/cover_letter/<int:doc_id>", methods=["GET", "POST"])
    @login_required
    def cover_letter(doc_id):
        """Draft, with AI, the manager's cover letter that forwards an existing letter to a higher authority."""
        from offices import OFFICE_CONFIGS, get_office_by_code, set_current_office
        from services.letter_builder import strip_office_codes

        doc = Document.query.get_or_404(doc_id)
        if not user_can_access_office(doc.office_code):
            flash("You do not have permission to open this document.", "danger")
            return redirect(url_for("documents"))
        if doc.doc_type == "reserved":
            flash("هذا رقم محجوز ولا يحتوي على خطاب.", "warning")
            return redirect(url_for("documents"))
        if doc.doc_type == "scanned":
            flash("هذا مستند ممسوح ضوئياً ولا يحتوي على نص يمكن تلخيصه.", "warning")
            return redirect(url_for("documents"))
        if doc.status != "approved" and not is_current_user_admin():
            flash("يمكن إنشاء خطاب التغطية بعد اعتماد المدير للخطاب الأصلي.", "warning")
            return redirect(url_for("documents"))

        own_office = get_office_by_code(doc.office_code)["code"]
        offices = [c for c in OFFICE_CONFIGS.values() if user_can_access_office(c["code"])]
        form = {
            "office": own_office,
            "recipient": "",
            "holder_name": "",
            "position": "",
            "notes": "",
            "subject": doc.subject or doc.file_title or "",
        }

        if request.method == "POST":
            form = {k: request.form.get(k, "").strip() for k in form}
            if form["office"] not in {c["code"] for c in offices}:
                flash("اختر الصفة التي يُرسل بها الخطاب.", "warning")
            elif not all(form[k] for k in ("recipient", "holder_name", "position", "subject")):
                flash("يرجى ملء جميع الحقول المطلوبة.", "warning")
            else:
                from services.cover_letter import draft_cover_letter, source_text
                from services.onedrive import download_file_from_share

                office_cfg = get_office_by_code(form["office"])
                signer = strip_office_codes(office_cfg.get("manager_title", ""))
                fetch = (
                    (lambda name, path: download_file_from_share(name, path, office_code=doc.office_code))
                    if os.environ.get("ONEDRIVE_SHARE_URL")
                    else None
                )
                try:
                    text = source_text(doc, {"generated": GENERATED_FOLDER}, fetch)
                except Exception:
                    logger.exception("Could not read document %s for a cover letter", doc.id)
                    text = ""
                if not text:
                    flash("تعذر قراءة نص الخطاب الأصلي، لذلك لا يمكن تلخيصه.", "danger")
                else:
                    result = draft_cover_letter(
                        doc,
                        text,
                        form["recipient"],
                        form["position"],
                        form["subject"],
                        signer,
                        form["notes"],
                        session["user"]["email"],
                        private=request.form.get("private") == "1",
                    )
                    if result["success"]:
                        set_current_office(form["office"])
                        return render_new_letter(
                            form["office"],
                            prefill={
                                "file_title": f"خطاب تغطية - {form['subject']}",
                                "recipient": form["recipient"],
                                "holder_name": form["holder_name"],
                                "position": form["position"],
                                "subject": form["subject"],
                                "sender": signer,
                                "body": result["html"],
                                "cover_for": doc.id,
                                "source_code": doc.full_code,
                                "model": result["model"],
                            },
                        )
                    flash(f"خطأ في توليد خطاب التغطية: {result['error']}", "danger")

        dean = suggest_addressee(own_office, "عميد", ("وكيل", "نائب"))
        president = suggest_addressee(own_office, "رئيس", ("نائب", "قسم", "مجلس"))
        presets = [
            {
                "label": "عميد الكلية",
                "recipient": "مكتب السيد الأستاذ الدكتور/ عميد كلية الهندسة",
                "holder_name": dean[0],
                "position": dean[1] or "عميد كلية الهندسة",
            },
            {
                "label": "رئيس الجامعة",
                "recipient": "مكتب السيد الأستاذ الدكتور/ رئيس الجامعة",
                "holder_name": president[0],
                "position": president[1] or "رئيس جامعة حورس",
            },
            {"label": "جهة أخرى", "recipient": "", "holder_name": "", "position": ""},
        ]
        return render_template("cover_letter.html", doc=doc, form=form, offices=offices, presets=presets)

    @app.route("/make_external/<int:doc_id>", methods=["POST"])
    @login_required
    def make_external(doc_id):
        """Turn an approved internal letter into an external one: same code and text, manager's signature."""
        doc = Document.query.get_or_404(doc_id)
        if not user_can_access_office(doc.office_code):
            flash("You do not have permission to modify this document.", "danger")
            return redirect(url_for("documents"))
        if not doc.is_internal or doc.doc_type != "direct":
            flash("هذا المستند ليس مراسلة داخلية.", "warning")
            return redirect(url_for("documents"))
        if doc.status != "approved":
            flash("لا يمكن التحويل إلى خطاب خارجي قبل اعتماد المدير.", "warning")
            return redirect(url_for("documents"))

        from offices import get_office_by_code
        from services.letter_builder import build_letter, load_options, with_opening

        office_cfg = get_office_by_code(doc.office_code)
        options = load_options(doc)
        body = doc.generated_body or ""
        if options is None:
            options = {}
            if re.search(r"\{\{(TABLE|IMAGE)_\d+\}\}", body):
                flash(
                    "هذا الخطاب قديم ويحتوي على جدول أو صورة غير محفوظة في النظام. افتحه من «تعديل» وأضفها إلى النص، ثم احفظ وحوّله.",
                    "warning",
                )
                return redirect(url_for("documents"))
            if doc.office_code == "CSED":
                body = with_opening(body)

        fields = letter_fields_from_doc(doc)
        fields.update(full_body=body, sender="", is_internal=False, manager_is_sender=False)
        options = {**options, "remove_signature": False, "internal_sender": doc.sender or ""}

        name = doc.generated_filename or f"{doc.full_code.replace(' ', '_')}.docx"
        path = os.path.join(GENERATED_FOLDER, name)
        new_path = os.path.join(GENERATED_FOLDER, f"external_{doc.id}_{name}")
        try:
            build_letter(
                os.path.join(BASE_DIR, office_cfg["template"]), new_path, doc.full_code, office_cfg, fields, options
            )
            os.replace(new_path, path)  # the old file stays untouched unless the new one is complete
        except Exception:
            logger.exception("Could not convert document %s to external", doc.id)
            flash("تعذر تحويل الخطاب إلى خارجي، ولم يتغير شيء.", "danger")
            return redirect(url_for("documents"))

        from services.pdf_converter import convert_docx_to_pdf

        pdf_name = name.rsplit(".", 1)[0] + ".pdf"
        pdf_path = os.path.join(GENERATED_FOLDER, pdf_name)
        doc.generated_filename = name
        doc.generated_pdf_filename = pdf_name if convert_docx_to_pdf(path, pdf_path) else None
        doc.is_internal = False
        doc.manager_is_sender = False
        doc.sender = office_cfg.get("manager_title", "")
        doc.generated_body = body
        doc.render_options = json.dumps(options, ensure_ascii=False)
        db.session.commit()

        if os.environ.get("ONEDRIVE_SHARE_URL"):
            import services.onedrive as od
            from services.onedrive import upload_file_to_share

            if not upload_file_to_share(path, name, office_code=doc.office_code):
                flash(f"تنبيه المزامنة مع OneDrive: {od.LAST_ERROR}", "warning")
            elif doc.generated_pdf_filename:
                upload_file_to_share(pdf_path, pdf_name, office_code=doc.office_code)
        flash(f"تم تحويل الخطاب <strong>{doc.full_code}</strong> إلى مراسلة خارجية بتوقيع المدير.", "success")
        return redirect(url_for("documents"))

    @app.route("/reject/<int:doc_id>", methods=["POST"])
    @login_required
    @admin_required
    def reject(doc_id):
        """Reject a pending document."""
        doc = Document.query.get_or_404(doc_id)
        user_email = session.get("user", {}).get("email", "")
        if not user_can_access_office(doc.office_code, user_email):
            flash(f"You do not have permission to reject documents for department {doc.office_code}.", "danger")
            return redirect(url_for("documents"))

        if doc.status != "pending":
            flash("Only pending documents can be rejected.", "warning")
            return redirect(url_for("documents"))

        doc.status = "rejected"
        db.session.commit()
        flash(f"Document {doc.full_code} has been rejected.", "info")
        return redirect(url_for("documents"))

    @app.route("/uploads/<path:filename>")
    @login_required
    def serve_upload(filename):
        return send_from_directory(UPLOAD_FOLDER, filename)
