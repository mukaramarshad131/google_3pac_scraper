"""Download routes for completed workbooks."""

from __future__ import annotations

from pathlib import Path

from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    send_file,
    session,
    url_for,
)

from config import Config
from services.logging_service import get_logger

logger = get_logger("app")

download_bp = Blueprint("download", __name__)


@download_bp.route("/download")
def download_current():
    """Download the output workbook for the active or completed job."""
    container = current_app.extensions["container"]
    status = container.queue.get_status()
    job = status.get("job")

    if not job:
        job_id = session.get("active_job_id")
        if job_id:
            data = container.checkpoints.load(job_id)
            if data and data.get("output_path"):
                path = Path(data["output_path"])
                if path.exists():
                    return _send(path)
        flash("No processed workbook is available to download.", "warning")
        return redirect(url_for("upload.index"))

    path = Path(job["output_path"])
    if not path.exists():
        flash("Output workbook not found on disk.", "danger")
        return redirect(url_for("processing.results_page"))
    return _send(path)


@download_bp.route("/download/<job_id>")
def download_job(job_id: str):
    """Download a workbook by job id via checkpoint metadata."""
    container = current_app.extensions["container"]
    data = container.checkpoints.load(job_id)
    if not data:
        # Fallback: look in output folder
        matches = list(Config.OUTPUT_FOLDER.glob(f"{job_id}_*.xlsx"))
        if not matches:
            flash("Workbook for that job was not found.", "danger")
            return redirect(url_for("upload.index"))
        return _send(matches[0])

    path = Path(data["output_path"])
    if not path.exists():
        flash("Output workbook not found on disk.", "danger")
        return redirect(url_for("upload.index"))
    return _send(path)


def _send(path: Path):
    logger.info("Download requested: %s", path.name)
    return send_file(
        path,
        as_attachment=True,
        download_name=path.name,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
