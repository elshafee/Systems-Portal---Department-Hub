"""Housekeeping: the scheduled database ping and clearing old previews."""

import os
from datetime import datetime

from access import admin_required, login_required
from config import PREVIEWS_FOLDER
from flask import abort, jsonify, request
from models import KeepAlive, db
from services.database import ping as ping_database

_last_preview_cleanup_date = None


def cleanup_old_previews():
    """
    Deletes preview files from PREVIEWS_FOLDER that were created on previous days
    or are older than 18 hours. Also cleans up on OneDrive.
    """
    now = datetime.now()
    if os.path.exists(PREVIEWS_FOLDER):
        for fname in os.listdir(PREVIEWS_FOLDER):
            fpath = os.path.join(PREVIEWS_FOLDER, fname)
            if os.path.isfile(fpath):
                try:
                    mtime = datetime.fromtimestamp(os.path.getmtime(fpath))
                    if mtime.date() < now.date() or (now - mtime).total_seconds() > 18 * 3600:
                        os.remove(fpath)
                        try:
                            from services.onedrive import delete_file_from_share

                            delete_file_from_share(fname, is_preview=True)
                        except Exception:
                            pass
                except Exception as e:
                    print(f"[Cleanup Previews Error] {e}")


def register(app):
    @app.before_request
    def check_daily_preview_cleanup():
        global _last_preview_cleanup_date
        today = datetime.now().date()
        if _last_preview_cleanup_date != today:
            _last_preview_cleanup_date = today
            cleanup_old_previews()

    @app.route("/api/keep-alive", methods=["GET", "POST"])
    def api_keep_alive():
        """
        Automated keep-alive endpoint.
        Performs a write operation into the database to generate active SQL traffic
        and prevent Supabase from pausing the project due to inactivity.
        """
        import hmac

        cron_secret = os.environ.get("CRON_SECRET", "")
        auth = request.headers.get("Authorization", "")
        if not cron_secret or not hmac.compare_digest(auth, f"Bearer {cron_secret}"):
            abort(403)
        results = {}
        try:
            ping = KeepAlive.query.filter_by(id=1).first()
            now = datetime.utcnow()
            if not ping:
                ping = KeepAlive(id=1, pinged_at=now, note=f"Automated keep-alive ping at {now.isoformat()}")
                db.session.add(ping)
            else:
                ping.pinged_at = now
                ping.note = f"Automated keep-alive ping at {now.isoformat()}"
            db.session.commit()
            results["primary_db"] = {"status": "success", "pinged_at": now.isoformat()}
        except Exception as e:
            db.session.rollback()
            print(f"[keep-alive] primary db error: {e}")
            results["primary_db"] = {"status": "error"}

        for key in ("SUPABASE_DB_URL_ESSIC", "SUPABASE_DB_URL_VICE_DEAN", "SUPABASE_DB_URL_AIE"):
            url = os.environ.get(key)
            if url and url != os.environ.get("SUPABASE_DB_URL"):
                try:
                    ping_database(url)
                    results[key] = "success"
                except Exception as e:
                    print(f"[keep-alive] {key} error: {e}")
                    results[key] = "error"

        return jsonify({"status": "completed", "results": results}), 200

    @app.route("/api/cleanup_previews", methods=["POST", "GET"])
    @login_required
    @admin_required
    def api_cleanup_previews():
        cleanup_old_previews()
        return jsonify({"success": True, "message": "Preview files cleaned up successfully."})
