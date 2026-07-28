"""Processing control routes: start, pause, resume, cancel, results."""

from __future__ import annotations

from pathlib import Path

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
from services.logging_service import LoggingService, get_logger
from utils.helpers import generate_job_id, safe_filename
from utils.validators import ValidationError

logger = get_logger("app")

processing_bp = Blueprint("processing", __name__)


def _wants_json() -> bool:
    return (
        request.is_json
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in request.headers.get("Accept", "")
    )


def _respond(success: bool, message: str, *, status: int = 200, **extra):
    payload = {"success": success, "message": message, **extra}
    if _wants_json():
        return jsonify(payload), status
    flash(message, "success" if success else "danger")
    redirect_to = extra.get("redirect") or url_for("processing.progress_page")
    return redirect(redirect_to)


def _load_result_rows(container, status: dict) -> list[dict]:
    """Load result rows from the active job output workbook."""
    job = status.get("job")
    if not job:
        return []
    path = Path(job["output_path"])
    if not path.exists():
        return []
    try:
        return container.excel.read_results_table(
            path=path,
            sheet_name=job["sheet_name"],
            keyword_column_index=int(job["keyword_column_index"]),
            limit=2000,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("Failed to read results table: %s", exc)
        return []


@processing_bp.route("/process/start", methods=["POST"])
def start_processing():
    """Auto-detect columns from the uploaded workbook and start processing."""
    container = current_app.extensions["container"]
    upload = session.get("upload")
    if not upload:
        return _respond(False, "Please upload a workbook first.", status=400, redirect=url_for("upload.index"))

    source = Path(upload["path"])
    if not source.exists():
        return _respond(False, "Uploaded file is missing on disk.", status=400, redirect=url_for("upload.index"))

    try:
        # Fully automatic — first sheet + auto-detected keyword column
        meta = container.excel.inspect(source)
        job_id = generate_job_id()
        output_name = f"{job_id}_{safe_filename(upload['filename'])}"
        output_path = Config.OUTPUT_FOLDER / output_name

        job = container.queue.create_job(
            source_path=source,
            output_path=output_path,
            sheet_name=meta.sheet_name,
            keyword_column=meta.keyword_column,
            keyword_column_index=meta.keyword_column_index,
            filename=upload["filename"],
            job_id=job_id,
        )
        container.queue.start()
        session["active_job_id"] = job.id
        logger.info(
            "Processing started for job %s (%s keywords, column=%s).",
            job.id,
            job.total_keywords if hasattr(job, "total_keywords") else len(job.tasks),
            meta.keyword_column,
        )
        return _respond(
            True,
            "Processing started.",
            job=job.to_dict(),
            detected_column=meta.keyword_column,
            redirect=url_for("processing.progress_page"),
        )
    except ValidationError as exc:
        return _respond(False, str(exc), status=400, redirect=url_for("upload.index"))
    except RuntimeError as exc:
        return _respond(False, str(exc), status=409, redirect=url_for("processing.progress_page"))
    except Exception as exc:  # noqa: BLE001
        logger.error("Failed to start processing: %s", exc)
        return _respond(False, f"Failed to start processing: {exc}", status=500, redirect=url_for("upload.index"))


@processing_bp.route("/process/pause", methods=["POST"])
def pause_processing():
    container = current_app.extensions["container"]
    try:
        job = container.queue.pause()
        return _respond(True, "Processing paused.", job=job.to_dict())
    except RuntimeError as exc:
        return _respond(False, str(exc), status=409)


@processing_bp.route("/process/resume", methods=["POST"])
def resume_processing():
    container = current_app.extensions["container"]
    data = request.get_json(silent=True) or request.form
    job_id = data.get("job_id") or session.get("active_job_id")

    try:
        status = container.queue.get_status()
        if status["job"] is None and job_id:
            container.queue.resume_from_checkpoint(job_id)
            job = container.queue.start()
        elif status["job"] and status["job"]["state"] == "Paused":
            job = container.queue.resume()
        elif status["job"] is None:
            latest = container.checkpoints.latest()
            if not latest:
                return _respond(False, "No job available to resume.", status=404, redirect=url_for("upload.index"))
            container.queue.resume_from_checkpoint(latest["job_id"])
            job = container.queue.start()
        else:
            job = container.queue.start()
        session["active_job_id"] = job.id
        return _respond(True, "Processing resumed.", job=job.to_dict(), redirect=url_for("processing.progress_page"))
    except RuntimeError as exc:
        return _respond(False, str(exc), status=409)
    except Exception as exc:  # noqa: BLE001
        logger.error("Resume failed: %s", exc)
        return _respond(False, f"Resume failed: {exc}", status=500)


@processing_bp.route("/process/cancel", methods=["POST"])
def cancel_processing():
    container = current_app.extensions["container"]
    try:
        job = container.queue.cancel()
        return _respond(True, "Processing cancelled.", job=job.to_dict())
    except RuntimeError as exc:
        return _respond(False, str(exc), status=409)


@processing_bp.route("/progress")
def progress_page():
    """Render the live progress dashboard."""
    container = current_app.extensions["container"]
    status = container.queue.get_status()
    recent_logs = LoggingService.get_recent_logs(80)
    return render_template(
        "progress.html",
        status=status,
        logs=recent_logs,
        poll_interval=Config.PROGRESS_POLL_INTERVAL_MS,
    )


@processing_bp.route("/results")
def results_page():
    """Render full results table with download action."""
    container = current_app.extensions["container"]
    status = container.queue.get_status()
    rows = _load_result_rows(container, status)
    progress = status.get("progress") or {}
    return render_template(
        "results.html",
        status=status,
        rows=rows,
        progress=progress,
    )
