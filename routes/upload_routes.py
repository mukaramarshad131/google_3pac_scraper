"""Upload routes — drag/drop then Start Processing (no column mapping UI)."""

from __future__ import annotations

from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from config import Config
from services.logging_service import get_logger
from utils.helpers import generate_job_id, safe_filename, utc_now_iso
from utils.validators import ValidationError, validate_upload_meta

logger = get_logger("app")

upload_bp = Blueprint("upload", __name__)


@upload_bp.route("/")
def index():
    """Render the upload dashboard."""
    from services.search_provider import get_provider_info

    container = current_app.extensions["container"]
    status = container.queue.get_status()
    checkpoints = container.checkpoints.list_checkpoints()[:5]
    upload = session.get("upload")
    provider = get_provider_info()
    return render_template(
        "index.html",
        status=status,
        checkpoints=checkpoints,
        upload=upload,
        provider=provider,
        config={
            "max_upload_mb": Config.MAX_CONTENT_LENGTH // (1024 * 1024),
            "worker_count": Config.WORKER_COUNT,
            "checkpoint_interval": Config.CHECKPOINT_INTERVAL,
        },
    )


@upload_bp.route("/upload", methods=["POST"])
def upload_file():
    """Accept an .xlsx upload, auto-inspect it, and store session metadata."""
    container = current_app.extensions["container"]
    wants_json = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in request.headers.get("Accept", "")
    )

    try:
        if "file" not in request.files:
            raise ValidationError("No file part in the request.")
        file = request.files["file"]
        validate_upload_meta(file.filename, file.mimetype)

        original_name = safe_filename(file.filename or "upload.xlsx")
        job_token = generate_job_id()[:12]
        stored_name = f"{job_token}_{original_name}"
        destination = Config.UPLOAD_FOLDER / stored_name
        file.save(destination)

        preview = container.excel.preview_columns(destination)
        # Fail early if workbook is empty / unreadable; column is always auto-resolved
        container.excel.inspect(destination)

        session["upload"] = {
            "path": str(destination),
            "filename": original_name,
            "stored_name": stored_name,
            "uploaded_at": utc_now_iso(),
            "preview": preview,
            "detected_column": preview.get("detected_keyword_column"),
            "row_count": preview.get("row_count"),
        }
        logger.info(
            "Uploaded workbook %s (%s rows, column=%s).",
            original_name,
            preview.get("row_count"),
            preview.get("detected_keyword_column"),
        )

        payload = {
            "success": True,
            "filename": original_name,
            "path": str(destination),
            "preview": preview,
            "detected_column": preview.get("detected_keyword_column"),
            "row_count": preview.get("row_count"),
        }
        if wants_json:
            return jsonify(payload)
        flash("Workbook uploaded. Click Start Processing to begin.", "success")
        return redirect(url_for("upload.index"))
    except ValidationError as exc:
        logger.warning("Upload validation failed: %s", exc)
        if wants_json:
            return jsonify({"success": False, "error": str(exc)}), 400
        flash(str(exc), "danger")
        return redirect(url_for("upload.index"))
    except Exception as exc:  # noqa: BLE001
        logger.error("Upload failed: %s", exc)
        if wants_json:
            return jsonify({"success": False, "error": f"Upload failed: {exc}"}), 500
        flash(f"Upload failed: {exc}", "danger")
        return redirect(url_for("upload.index"))
