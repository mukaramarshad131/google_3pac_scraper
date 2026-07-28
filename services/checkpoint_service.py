"""Checkpoint persistence for crash-safe resume."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from config import Config
from services.logging_service import get_logger
from utils.helpers import ensure_parent, utc_now_iso

logger = get_logger("checkpoint")


class CheckpointService:
    """Persists and restores job/queue state to the checkpoints directory."""

    def __init__(self, checkpoint_folder: Path | None = None) -> None:
        self.checkpoint_folder = checkpoint_folder or Config.CHECKPOINT_FOLDER
        self.checkpoint_folder.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _path_for_job(self, job_id: str) -> Path:
        return self.checkpoint_folder / f"{job_id}.json"

    def save(
        self,
        job_id: str,
        *,
        queue_state: dict[str, Any],
        progress: dict[str, Any],
        workbook_path: str,
        output_path: str,
        keyword_column: str,
        keyword_column_index: int,
        sheet_name: str,
        completed_rows: list[int],
        failed_rows: list[int] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> Path:
        """Write a checkpoint snapshot atomically."""
        payload: dict[str, Any] = {
            "job_id": job_id,
            "saved_at": utc_now_iso(),
            "workbook_path": workbook_path,
            "output_path": output_path,
            "keyword_column": keyword_column,
            "keyword_column_index": keyword_column_index,
            "sheet_name": sheet_name,
            "completed_rows": completed_rows,
            "failed_rows": failed_rows or [],
            "queue_state": queue_state,
            "progress": progress,
            "extra": extra or {},
        }
        path = self._path_for_job(job_id)
        temp_path = path.with_suffix(".json.tmp")
        with self._lock:
            ensure_parent(temp_path)
            temp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            temp_path.replace(path)
        logger.info(
            "Checkpoint saved for job %s (%s completed rows).",
            job_id,
            len(completed_rows),
        )
        return path

    def load(self, job_id: str) -> dict[str, Any] | None:
        path = self._path_for_job(job_id)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            logger.info("Checkpoint loaded for job %s.", job_id)
            return data
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to load checkpoint for job %s: %s", job_id, exc)
            return None

    def delete(self, job_id: str) -> None:
        path = self._path_for_job(job_id)
        with self._lock:
            if path.exists():
                path.unlink()
                logger.info("Checkpoint deleted for job %s.", job_id)

    def list_checkpoints(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for path in sorted(self.checkpoint_folder.glob("*.json"), reverse=True):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                results.append(
                    {
                        "job_id": data.get("job_id", path.stem),
                        "saved_at": data.get("saved_at"),
                        "progress": data.get("progress", {}),
                        "workbook_path": data.get("workbook_path"),
                        "output_path": data.get("output_path"),
                        "path": str(path),
                    }
                )
            except Exception:  # noqa: BLE001
                continue
        return results

    def latest(self) -> dict[str, Any] | None:
        items = self.list_checkpoints()
        return items[0] if items else None
