"""Dedicated Excel writer — workers never block on workbook I/O."""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

from config import Config
from services.excel_service import ExcelService
from services.logging_service import get_logger
from services.pipeline.models import KeywordResult, SENTINEL_RESULT

logger = get_logger("processing")
perf_logger = get_logger("performance")
error_logger = get_logger("errors")


class ExcelWriterWorker:
    """
    Consumes KeywordResult items and writes them in batches.

    Saves the workbook periodically (by row count or elapsed time), not
    after every single row — critical for 100k–500k jobs.
    """

    def __init__(
        self,
        excel: ExcelService,
        result_queue: queue.Queue,
        *,
        on_written: Callable[[KeywordResult], None] | None = None,
        on_flush: Callable[[], None] | None = None,
    ) -> None:
        self._excel = excel
        self._queue = result_queue
        self._on_written = on_written
        self._on_flush = on_flush
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._pending = 0
        self._last_save = time.monotonic()
        self._written_total = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="excel-writer",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            "Excel writer started (batch=%s, save_interval=%.1fs).",
            Config.EXCEL_WRITE_BATCH_SIZE,
            Config.EXCEL_SAVE_INTERVAL_SECONDS,
        )

    def join(self, timeout: float | None = 120.0) -> None:
        if self._thread:
            self._thread.join(timeout=timeout)

    def _run(self) -> None:
        batch: list[KeywordResult] = []
        try:
            while not self._stop.is_set():
                try:
                    item = self._queue.get(timeout=0.5)
                except queue.Empty:
                    if batch:
                        self._flush_batch(batch)
                        batch.clear()
                    continue

                if item is SENTINEL_RESULT:
                    if batch:
                        self._flush_batch(batch)
                        batch.clear()
                    self._excel.force_save()
                    self._queue.task_done()
                    logger.info(
                        "Excel writer drained (%s rows written this session).",
                        self._written_total,
                    )
                    break

                assert isinstance(item, KeywordResult)
                batch.append(item)
                self._queue.task_done()

                should_flush = len(batch) >= Config.EXCEL_WRITE_BATCH_SIZE
                should_save_time = (
                    time.monotonic() - self._last_save
                ) >= Config.EXCEL_SAVE_INTERVAL_SECONDS
                if should_flush or should_save_time:
                    self._flush_batch(batch)
                    batch.clear()
        except Exception as exc:  # noqa: BLE001
            error_logger.error("Excel writer crashed: %s", exc, exc_info=True)
            try:
                if batch:
                    self._flush_batch(batch)
            except Exception:  # noqa: BLE001
                pass

    def _flush_batch(self, batch: list[KeywordResult]) -> None:
        if not batch:
            return
        started = time.monotonic()
        try:
            self._excel.write_results_batch(
                [item.to_excel_kwargs() for item in batch]
            )
            self._excel.save()
            self._last_save = time.monotonic()
            self._written_total += len(batch)
            for item in batch:
                if self._on_written:
                    self._on_written(item)
            if self._on_flush:
                self._on_flush()
            perf_logger.info(
                "Excel flush: %s rows in %.3fs (total_written=%s)",
                len(batch),
                time.monotonic() - started,
                self._written_total,
            )
        except Exception as exc:  # noqa: BLE001
            error_logger.error("Excel batch write failed: %s", exc, exc_info=True)
            raise
