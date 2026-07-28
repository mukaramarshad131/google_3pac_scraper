"""Progress tracking service for long-running processing jobs."""

from __future__ import annotations

import threading
import time
from typing import Any

from utils.constants import EMPTY_STATS, JobState
from utils.helpers import percent, utc_now_iso


class ProgressService:
    """Thread-safe progress / statistics tracker."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stats: dict[str, Any] = dict(EMPTY_STATS)
        self._started_at: float | None = None
        self._history: list[float] = []

    def reset(self, total: int = 0, status: str = JobState.IDLE.value) -> None:
        with self._lock:
            self._stats = dict(EMPTY_STATS)
            self._stats["total"] = total
            self._stats["remaining"] = total
            self._stats["status"] = status
            self._stats["updated_at"] = utc_now_iso()
            self._started_at = None
            self._history = []

    def start(self, total: int) -> None:
        with self._lock:
            self.reset(total=total, status=JobState.RUNNING.value)
            self._started_at = time.monotonic()
            self._stats["started_at"] = utc_now_iso()

    def set_status(self, status: str) -> None:
        with self._lock:
            self._stats["status"] = status
            self._stats["updated_at"] = utc_now_iso()

    def set_current(self, keyword: str | None, row: int | None) -> None:
        with self._lock:
            self._stats["current_keyword"] = keyword
            self._stats["current_row"] = row
            self._stats["updated_at"] = utc_now_iso()

    def set_message(self, message: str | None) -> None:
        with self._lock:
            self._stats["message"] = message
            self._stats["updated_at"] = utc_now_iso()

    def set_batch(self, progress: int, size: int | None) -> None:
        with self._lock:
            self._stats["batch_progress"] = progress
            self._stats["batch_size"] = size
            self._stats["updated_at"] = utc_now_iso()

    def record_success(self, local_pack_found: bool = False) -> None:
        with self._lock:
            self._stats["processed"] += 1
            if local_pack_found:
                self._stats["local_pack_found"] += 1
            self._recalculate()

    def record_failure(self) -> None:
        with self._lock:
            self._stats["processed"] += 1
            self._stats["failures"] += 1
            self._recalculate()

    def record_skip(self) -> None:
        with self._lock:
            self._stats["processed"] += 1
            self._stats["skipped"] += 1
            self._recalculate()

    def record_retry(self) -> None:
        with self._lock:
            self._stats["retries"] += 1
            self._stats["updated_at"] = utc_now_iso()

    def undo_failure_for_retry(self) -> None:
        """Adjust counters when a failed row is re-queued for another attempt."""
        with self._lock:
            if int(self._stats.get("failures") or 0) > 0:
                self._stats["failures"] -= 1
            if int(self._stats.get("processed") or 0) > 0:
                self._stats["processed"] -= 1
            self._recalculate()

    def restore(self, snapshot: dict[str, Any]) -> None:
        """Restore progress from a checkpoint snapshot."""
        with self._lock:
            restored = dict(EMPTY_STATS)
            restored.update({k: snapshot.get(k, restored.get(k)) for k in restored})
            for key in ("started_at", "updated_at", "job_id", "filename"):
                if key in snapshot:
                    restored[key] = snapshot[key]
            self._stats = restored
            self._started_at = time.monotonic()
            self._history = []
            self._recalculate()

    def _recalculate(self) -> None:
        total = int(self._stats.get("total") or 0)
        processed = int(self._stats.get("processed") or 0)
        remaining = max(total - processed, 0)
        self._stats["remaining"] = remaining
        self._stats["progress_percent"] = percent(processed, total)

        now = time.monotonic()
        self._history.append(now)
        # Keep last 50 completion timestamps for rolling speed
        if len(self._history) > 50:
            self._history = self._history[-50:]

        average_speed = 0.0
        eta = None
        elapsed_seconds = 0.0
        if self._started_at and processed > 0:
            elapsed = max(now - self._started_at, 0.001)
            elapsed_seconds = round(elapsed, 1)
            average_speed = round(processed / elapsed, 3)
            if average_speed > 0 and remaining > 0:
                eta = round(remaining / average_speed, 1)
        elif self._started_at:
            elapsed_seconds = round(max(now - self._started_at, 0.0), 1)

        self._stats["average_speed"] = average_speed
        self._stats["elapsed_seconds"] = elapsed_seconds
        self._stats["estimated_remaining_seconds"] = eta
        self._stats["updated_at"] = utc_now_iso()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._stats)
