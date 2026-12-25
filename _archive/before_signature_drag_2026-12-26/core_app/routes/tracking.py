"""Which letters were sent, who received them, and the replies."""

import os
from datetime import datetime

from access import (
    get_user_allowed_offices,
    is_current_user_admin,
    is_current_user_super_admin,
    login_required,
    user_can_access_office,
)
from config import ALLOWED_RESPONSE_EXT, BASE_DIR, RESPONSES_FOLDER
from flask import flash, redirect, render_template, request, send_file, session, url_for
from models import Document, db
from werkzeug.utils import secure_filename

from routes.letters import without_text


def allowed_response_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_RESPONSE_EXT


def register(app):
    @app.route("/tracking")
    @login_required
    def tracking():
        """Document tracking & response follow-up page for internal correspondence."""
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

        total_sent = 0
        awaiting_response = 0
        received_count = 0
        overdue_count = 0
        no_response_count = 0
        not_sent_count = 0

        for d in all_docs:
            if d.is_sent:
                total_sent += 1
                if d.response_status == "received":
                    received_count += 1
                elif d.is_overdue:
                    overdue_count += 1
                elif d.response_status == "awaiting_response":
                    awaiting_response += 1
                elif d.response_status == "no_response_needed" or not d.requires_response:
                    no_response_count += 1
            else:
                not_sent_count += 1

        stats = {
            "total_sent": total_sent,
            "awaiting_response": awaiting_response,
            "received": received_count,
            "overdue": overdue_count,
            "no_response_needed": no_response_count,
            "not_sent": not_sent_count,
            "total": len(all_docs),
        }

        return render_template(
            "tracking.html",
            documents=all_docs,
            stats=stats,
            now=datetime.now(),
            is_admin=is_admin,
            selected_office=selected_office,
        )

    @app.route("/documents/<int:doc_id>/track", methods=["POST"])
    @login_required
    def update_document_tracking(doc_id):
        """Update tracking and response info for an internal document."""
        doc = Document.query.get_or_404(doc_id)
        user_email = session.get("user", {}).get("email", "")
        if not user_can_access_office(doc.office_code, user_email):
            flash("You do not have permission to edit this document's tracking info.", "danger")
            return redirect(request.referrer or url_for("tracking"))

        is_sent = request.form.get("is_sent") in ("1", "true", "on")
        response_status = request.form.get("response_status", "").strip()

        # If the user selected 'received' or 'awaiting_response' or specified sent_date, infer that it is sent
        sent_date_val = request.form.get("sent_date", "").strip()
        if response_status in ("received", "awaiting_response") or (sent_date_val and is_sent is not False):
            is_sent = True

        doc.is_sent = is_sent

        if sent_date_val:
            try:
                doc.sent_date = datetime.strptime(sent_date_val, "%Y-%m-%d")
            except ValueError:
                try:
                    doc.sent_date = datetime.strptime(sent_date_val, "%Y-%m-%dT%H:%M")
                except ValueError:
                    doc.sent_date = datetime.utcnow()
        elif is_sent and not doc.sent_date:
            doc.sent_date = datetime.utcnow()
        elif not is_sent:
            doc.sent_date = None

        doc.sent_method = request.form.get("sent_method", "").strip() or None
        doc.sent_by = request.form.get("sent_by", "").strip() or session.get("user", {}).get("name", "")
        doc.received_by = request.form.get("received_by", "").strip() or None
        doc.sent_notes = request.form.get("sent_notes", "").strip() or None

        requires_response = request.form.get("requires_response") in ("1", "true", "on")
        if response_status in ("awaiting_response", "received"):
            requires_response = True
        doc.requires_response = requires_response

        deadline_val = request.form.get("response_deadline", "").strip()
        if deadline_val and requires_response:
            try:
                doc.response_deadline = datetime.strptime(deadline_val, "%Y-%m-%d").date()
            except ValueError:
                pass
        elif not requires_response:
            doc.response_deadline = None

        if not is_sent and not response_status:
            response_status = "not_sent"
        elif not response_status:
            response_status = "awaiting_response" if requires_response else "no_response_needed"
        doc.response_status = response_status

        resp_date_val = request.form.get("response_date", "").strip()
        if resp_date_val and response_status == "received":
            try:
                doc.response_date = datetime.strptime(resp_date_val, "%Y-%m-%d")
            except ValueError:
                try:
                    doc.response_date = datetime.strptime(resp_date_val, "%Y-%m-%dT%H:%M")
                except ValueError:
                    doc.response_date = datetime.utcnow()
        elif response_status == "received" and not doc.response_date:
            doc.response_date = datetime.utcnow()
        elif response_status != "received":
            doc.response_date = None

        doc.response_ref = request.form.get("response_ref", "").strip() or None
        doc.response_summary = request.form.get("response_summary", "").strip() or None
        doc.followup_notes = request.form.get("followup_notes", "").strip() or None

        # Handle response file attachment
        if "response_file" in request.files:
            resp_file = request.files["response_file"]
            if resp_file and resp_file.filename and allowed_response_file(resp_file.filename):
                import uuid

                ext = resp_file.filename.rsplit(".", 1)[1].lower()
                safe_name = secure_filename(resp_file.filename.rsplit(".", 1)[0])
                gen_resp_filename = f"resp_{doc.id}_{uuid.uuid4().hex[:6]}_{safe_name}.{ext}"
                resp_path = os.path.join(RESPONSES_FOLDER, gen_resp_filename)
                resp_file.save(resp_path)
                doc.response_file = gen_resp_filename
                doc.response_received_by = session.get("user", {}).get("name", "")

        db.session.commit()
        flash(f"Tracking details for Code No <strong>{doc.full_code}</strong> have been updated.", "success")
        return redirect(request.referrer or url_for("tracking"))

    @app.route("/download_response/<int:doc_id>")
    @login_required
    def download_response(doc_id):
        """Download attached response file for a document."""
        doc = Document.query.get_or_404(doc_id)
        if not user_can_access_office(doc.office_code):
            flash("Permission denied.", "danger")
            return redirect(url_for("tracking"))
        if not doc.response_file:
            flash("No response file attached to this document.", "warning")
            return redirect(request.referrer or url_for("tracking"))

        file_path = os.path.join(RESPONSES_FOLDER, doc.response_file)
        if not os.path.exists(file_path):
            alt_path = os.path.join(BASE_DIR, "uploads", "responses", doc.response_file)
            if os.path.exists(alt_path):
                file_path = alt_path
            else:
                flash("Response file not found on disk.", "danger")
                return redirect(request.referrer or url_for("tracking"))
        return send_file(file_path, as_attachment=True, download_name=doc.response_file)

    @app.route("/view_response/<int:doc_id>")
    @login_required
    def view_response(doc_id):
        """View attached response file inline in browser (for PDF and images)."""
        doc = Document.query.get_or_404(doc_id)
        if not user_can_access_office(doc.office_code):
            flash("Permission denied.", "danger")
            return redirect(url_for("tracking"))
        if not doc.response_file:
            flash("No response file attached to this document.", "warning")
            return redirect(request.referrer or url_for("tracking"))

        file_path = os.path.join(RESPONSES_FOLDER, doc.response_file)
        if not os.path.exists(file_path):
            alt_path = os.path.join(BASE_DIR, "uploads", "responses", doc.response_file)
            if os.path.exists(alt_path):
                file_path = alt_path
            else:
                flash("Response file not found on disk.", "danger")
                return redirect(request.referrer or url_for("tracking"))
        return send_file(file_path, as_attachment=False)

    @app.route("/documents/<int:doc_id>/delete_response_file", methods=["POST"])
    @login_required
    def delete_response_file(doc_id):
        """Delete attached response file."""
        doc = Document.query.get_or_404(doc_id)
        if not user_can_access_office(doc.office_code):
            flash("Permission denied.", "danger")
            return redirect(url_for("tracking"))
        if doc.response_file:
            file_path = os.path.join(RESPONSES_FOLDER, doc.response_file)
            if os.path.exists(file_path):
                try:
                    os.remove(file_path)
                except OSError:
                    pass
            doc.response_file = None
            db.session.commit()
            flash(f"Attached response file removed for Code No {doc.full_code}.", "info")
        return redirect(request.referrer or url_for("tracking"))
