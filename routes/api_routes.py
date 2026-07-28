"""JSON API routes for progress, logs, health, and checkpoints."""

from __future__ import annotations

from flask import Blueprint, current_app, jsonify, request

from config import Config
from services.logging_service import LoggingService, get_logger

logger = get_logger("app")

api_bp = Blueprint("api", __name__, url_prefix="/api")


@api_bp.route("/health")
def health_check():
    """Simple health probe."""
    container = current_app.extensions["container"]
    status = container.queue.get_status()
    return jsonify(
        {
            "status": "ok",
            "service": "Google Local Pack Analyzer",
            "job_state": (status.get("progress") or {}).get("status"),
            "playwright_started": container.playwright.is_started,
        }
    )


@api_bp.route("/progress")
def progress():
    """Return live progress and job metadata."""
    container = current_app.extensions["container"]
    status = container.queue.get_status()
    return jsonify({"success": True, **status})


@api_bp.route("/logs")
def logs():
    """Return recent in-memory log entries."""
    limit = request.args.get("limit", default=100, type=int)
    level = request.args.get("level", default=None, type=str)
    limit = max(1, min(limit, 500))
    records = LoggingService.get_recent_logs(limit=limit, level=level)
    return jsonify({"success": True, "logs": records, "count": len(records)})


@api_bp.route("/checkpoints")
def checkpoints():
    """List available checkpoints for resume."""
    container = current_app.extensions["container"]
    items = container.checkpoints.list_checkpoints()
    return jsonify({"success": True, "checkpoints": items})


@api_bp.route("/config")
def public_config():
    """Expose non-sensitive runtime configuration to the UI."""
    from services.search_provider import get_provider_info

    info = get_provider_info()
    return jsonify(
        {
            "success": True,
            "config": {
                "checkpoint_interval": Config.CHECKPOINT_INTERVAL,
                "max_retries": Config.MAX_RETRIES,
                "worker_count": Config.WORKER_COUNT,
                "poll_interval_ms": Config.PROGRESS_POLL_INTERVAL_MS,
                "headless": Config.PLAYWRIGHT_HEADLESS,
                "max_upload_mb": Config.MAX_CONTENT_LENGTH // (1024 * 1024),
                "scrape_provider": info.name,
                "provider_ready": info.ready,
                "provider_message": info.message,
            },
        }
    )


@api_bp.route("/results")
def results_api():
    """Return full result rows for the active job (for live results UI)."""
    from pathlib import Path

    container = current_app.extensions["container"]
    status = container.queue.get_status()
    job = status.get("job")
    rows: list = []
    if job:
        path = Path(job["output_path"])
        if path.exists():
            try:
                rows = container.excel.read_results_table(
                    path=path,
                    sheet_name=job["sheet_name"],
                    keyword_column_index=int(job["keyword_column_index"]),
                )
            except Exception as exc:  # noqa: BLE001
                return jsonify({"success": False, "error": str(exc)}), 500
    return jsonify({"success": True, "rows": rows, "count": len(rows), **status})

