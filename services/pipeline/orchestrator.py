"""
Threaded producer-consumer pipeline (Playwright-safe).

Architecture:
  Excel stream (producer thread)
       ↓
  Job Queue (bounded)
       ↓
  Worker Pool (BrowserPool — 1 Playwright / N API workers)
       ↓
  Result Queue (bounded)
       ↓
  Excel Writer thread (batched writes / periodic save)

Note: Playwright's sync API is greenlet-bound to one OS thread. Browser
start/search/recycle/stop all run on the job pipeline thread (inline worker).
Producer + Excel writer stay on separate threads (no Playwright calls).
"""

from __future__ import annotations

import queue
import random
import threading
import time
from pathlib import Path
from typing import Any, Callable

from config import Config
from services.excel_service import ExcelService, KeywordRow
from services.logging_service import get_logger
from services.pipeline.browser_pool import BrowserPool
from services.pipeline.thread_local_browser_pool import ThreadLocalBrowserPool
from services.pipeline.excel_writer import ExcelWriterWorker
from services.pipeline.models import (
    KeywordJob,
    KeywordResult,
    SENTINEL_JOB,
    SENTINEL_RESULT,
)
from services.playwright_service import CAPTCHA_ERROR_PREFIX
from services.progress_service import ProgressService
from services.result_validator import validate_parse_result
from utils.constants import TaskState
from utils.helpers import utc_now_iso
from utils.query_builder import build_search_query

logger = get_logger("processing")
perf_logger = get_logger("performance")
error_logger = get_logger("errors")


class PipelineOrchestrator:
    """Runs one job through the producer → workers → excel-writer pipeline."""

    def __init__(
        self,
        *,
        excel: ExcelService,
        browser_pool: BrowserPool,
        progress: ProgressService,
        pause_event: threading.Event,
        is_cancelled: Callable[[], bool],
        on_result_committed: Callable[[KeywordResult], None] | None = None,
        on_checkpoint_tick: Callable[[], None] | None = None,
    ) -> None:
        self.excel = excel
        self.browser_pool = browser_pool
        self.progress = progress
        self._pause_event = pause_event
        self._is_cancelled = is_cancelled
        self._on_result_committed = on_result_committed
        self._on_checkpoint_tick = on_checkpoint_tick

        self._job_queue: queue.Queue = queue.Queue(maxsize=Config.JOB_QUEUE_MAXSIZE)
        self._result_queue: queue.Queue = queue.Queue(
            maxsize=Config.RESULT_QUEUE_MAXSIZE
        )
        self._writer: ExcelWriterWorker | None = None
        self._failed_for_retry: list[KeywordJob] = []
        self._failed_lock = threading.Lock()
        self._cooldown_lock = threading.Lock()
        self._batches_completed = 0
        self._successful_keywords = 0
        self._captcha_streak = 0
        self._captcha_safety_stop = False

    def run(
        self,
        *,
        output_path: Path,
        sheet_name: str,
        keyword_column_index: int,
        skip_rows: set[int],
        worker_count: int,
    ) -> None:
        """Blocking entry — called from the job worker thread."""
        workers = max(1, worker_count)

        self._failed_for_retry.clear()
        self._successful_keywords = int(
            self.progress.snapshot().get("local_pack_found") or 0
        )
        self._writer = ExcelWriterWorker(
            self.excel,
            self._result_queue,
            on_written=self._handle_written,
            on_flush=self._on_checkpoint_tick,
        )
        self._writer.start()

        started = time.monotonic()
        use_inline = self._requires_inline_browser_worker(workers)
        logger.info(
            "Pipeline starting (inline_browser=%s, workers=%s).",
            use_inline,
            workers,
        )
        try:
            # Playwright sync API is greenlet-bound: start + search MUST share one OS thread.
            self.browser_pool.start()
            self._run_pass(
                output_path=output_path,
                sheet_name=sheet_name,
                keyword_column_index=keyword_column_index,
                skip_rows=skip_rows,
                worker_count=workers,
                jobs=None,
                inline_browser_worker=use_inline,
            )
            if (
                Config.FINAL_RETRY_PASS
                and not self._is_cancelled()
                and not self._captcha_safety_stop
            ):
                retry_jobs = list(self._failed_for_retry)
                self._failed_for_retry.clear()
                if retry_jobs:
                    logger.info(
                        "Final retry pass: re-queueing %s failed keywords.",
                        len(retry_jobs),
                    )
                    for job in retry_jobs:
                        self.progress.undo_failure_for_retry()
                        job.state = TaskState.RETRYING.value
                    self._run_pass(
                        output_path=output_path,
                        sheet_name=sheet_name,
                        keyword_column_index=keyword_column_index,
                        skip_rows=set(),
                        worker_count=workers,
                        jobs=retry_jobs,
                        inline_browser_worker=use_inline,
                    )
        finally:
            try:
                self._result_queue.put(SENTINEL_RESULT, timeout=30)
            except queue.Full:
                error_logger.error("Result queue full when sending writer sentinel.")
            if self._writer:
                self._writer.join(timeout=180)
            perf_logger.info(
                "Pipeline finished in %.2fs.",
                time.monotonic() - started,
            )

    def _requires_inline_browser_worker(self, workers: int) -> bool:
        """Playwright sync API needs start+search on same thread unless thread-local pool."""
        if isinstance(self.browser_pool, ThreadLocalBrowserPool):
            return False
        provider = getattr(self.browser_pool, "provider", None)
        if workers != 1:
            return False
        if getattr(provider, "requires_inline_worker", False):
            return True
        name = type(provider).__name__.lower()
        return "playwright" in name

    def _run_pass(
        self,
        *,
        output_path: Path,
        sheet_name: str,
        keyword_column_index: int,
        skip_rows: set[int],
        worker_count: int,
        jobs: list[KeywordJob] | None,
        inline_browser_worker: bool,
    ) -> None:
        """Start producer + workers, wait until they finish."""
        producer = threading.Thread(
            target=self._producer,
            name="pipeline-producer",
            kwargs={
                "output_path": output_path,
                "sheet_name": sheet_name,
                "keyword_column_index": keyword_column_index,
                "skip_rows": skip_rows,
                "worker_count": worker_count,
                "jobs": jobs,
            },
            daemon=True,
        )
        producer.start()

        if inline_browser_worker:
            # Run on THIS thread — same greenlet/thread as browser_pool.start()
            logger.info(
                "Playwright worker running inline (avoids greenlet cross-thread error)."
            )
            self._worker(0)
            producer.join()
            return

        threads: list[threading.Thread] = [producer]
        for i in range(worker_count):
            t = threading.Thread(
                target=self._worker,
                name=f"pipeline-worker-{i}",
                args=(i,),
                daemon=True,
            )
            threads.append(t)
            t.start()

        for t in threads:
            t.join()

    def _producer(
        self,
        *,
        output_path: Path,
        sheet_name: str,
        keyword_column_index: int,
        skip_rows: set[int],
        worker_count: int,
        jobs: list[KeywordJob] | None,
    ) -> None:
        """Stream keywords (or a retry list) into the bounded job queue."""
        enqueued = 0
        try:
            if jobs is not None:
                    for job in jobs:
                        if self._is_cancelled() or self._captcha_safety_stop:
                            break
                        self._wait_if_paused()
                        job.keyword = build_search_query(job.keyword)
                        self._put_job(job)
                        enqueued += 1
            else:
                pending_skip = set(skip_rows)
                cursor = 1
                while not self._is_cancelled() and not self._captcha_safety_stop:
                    self._wait_if_paused()
                    chunk, cursor = self._stream_chunk(
                        output_path=output_path,
                        sheet_name=sheet_name,
                        keyword_column_index=keyword_column_index,
                        skip_rows=pending_skip,
                        start_after=cursor,
                    )
                    if not chunk:
                        break
                    for row in chunk:
                        if self._is_cancelled() or self._captcha_safety_stop:
                            break
                        self._wait_if_paused()
                        query = build_search_query(row.keyword)
                        self._put_job(
                            KeywordJob(
                                excel_row=row.excel_row,
                                keyword=query,
                                locality=row.keyword.strip(),
                            )
                        )
                        enqueued += 1
                        if enqueued == 1:
                            logger.info(
                                "First keyword queued: row %s → '%s' (locality='%s')",
                                row.excel_row,
                                query,
                                row.keyword.strip(),
                            )
            logger.info("Producer finished — enqueued %s keywords.", enqueued)
        except Exception as exc:  # noqa: BLE001
            error_logger.error("Producer crashed: %s", exc, exc_info=True)
        finally:
            for _ in range(worker_count):
                self._put_job(SENTINEL_JOB)

    def _stream_chunk(
        self,
        *,
        output_path: Path,
        sheet_name: str,
        keyword_column_index: int,
        skip_rows: set[int],
        start_after: int,
    ) -> tuple[list[KeywordRow], int]:
        chunk: list[KeywordRow] = []
        last_row = start_after
        for row in self.excel.iter_keywords_from(
            start_after_row=start_after,
            path=output_path,
            sheet_name=sheet_name,
            keyword_column_index=keyword_column_index,
            skip_rows=skip_rows,
            limit=Config.PRODUCER_BATCH_SIZE,
        ):
            chunk.append(row)
            last_row = row.excel_row
        return chunk, last_row

    def _worker(self, worker_id: int) -> None:
        logger.info("Pipeline worker %s started.", worker_id)
        if isinstance(self.browser_pool, ThreadLocalBrowserPool):
            self.browser_pool.bind_worker(worker_id)
        batch_count = 0
        batch_target = self._next_batch_size()
        if worker_id == 0:
            self.progress.set_batch(0, batch_target)
        try:
            while not self._is_cancelled():
                self._wait_if_paused()
                item = self._get_job()
                if item is None:
                    continue
                if item is SENTINEL_JOB:
                    break
                assert isinstance(item, KeywordJob)
                result = self._process_job(item)
                with self._cooldown_lock:
                    if result.state == TaskState.COMPLETED.value:
                        self._successful_keywords += 1
                        success_count = self._successful_keywords
                    else:
                        success_count = self._successful_keywords
                if result.state == TaskState.COMPLETED.value:
                    self._apply_success_cooldown(success_count)
                self._record_progress(result)
                self._put_result(result)
                if self._captcha_safety_stop:
                    logger.warning("CAPTCHA safety stop triggered; ending current pass.")
                    break
                batch_count += 1
                if worker_id == 0:
                    self.progress.set_batch(batch_count, batch_target)
                # Optional soft pause — disabled when cooldown max is 0 (max speed)
                if (
                    Config.BATCH_COOLDOWN_MAX_SECONDS > 0
                    and batch_count >= batch_target
                ):
                    self._batch_cooldown(batch_count)
                    batch_count = 0
                    batch_target = self._next_batch_size()
                    if worker_id == 0:
                        self.progress.set_batch(0, batch_target)
        except Exception as exc:  # noqa: BLE001
            error_logger.error(
                "Pipeline worker %s crashed: %s", worker_id, exc, exc_info=True
            )
        logger.info("Pipeline worker %s stopped.", worker_id)

    def _put_job(self, job: Any) -> None:
        while not self._is_cancelled() and not self._captcha_safety_stop:
            try:
                self._job_queue.put(job, timeout=0.5)
                return
            except queue.Full:
                self._wait_if_paused()
        try:
            self._job_queue.put_nowait(job)
        except queue.Full:
            pass

    def _get_job(self) -> Any | None:
        try:
            return self._job_queue.get(timeout=0.5)
        except queue.Empty:
            return None

    def _put_result(self, result: KeywordResult) -> None:
        while not self._is_cancelled():
            try:
                self._result_queue.put(result, timeout=0.5)
                return
            except queue.Full:
                time.sleep(0.05)
        try:
            self._result_queue.put_nowait(result)
        except queue.Full:
            error_logger.error(
                "Dropped result for row %s — result queue full on cancel.",
                result.excel_row,
            )

    def _process_job(self, job: KeywordJob) -> KeywordResult:
        self.progress.set_current(job.keyword, job.excel_row)
        self.progress.set_message(None)
        logger.info("Processing row %s: %s", job.excel_row, job.keyword)

        if not job.keyword.strip():
            return KeywordResult(
                excel_row=job.excel_row,
                keyword=job.keyword,
                state=TaskState.SKIPPED.value,
                error="Empty keyword",
            )

        try:
            search = self.browser_pool.search(job.keyword, locality=job.locality)
        except Exception as exc:  # noqa: BLE001
            error_logger.error(
                "Search failed row %s (%s): %s",
                job.excel_row,
                job.keyword,
                exc,
                exc_info=True,
            )
            with self._failed_lock:
                self._failed_for_retry.append(job)
            return KeywordResult(
                excel_row=job.excel_row,
                keyword=job.keyword,
                state=TaskState.FAILED.value,
                local_pack_found="No",
                business_count=0,
                business_names="N/A",
                error=str(exc),
            )

        is_captcha = bool(
            search.captcha
            or (search.error and CAPTCHA_ERROR_PREFIX in (search.error or ""))
        )
        if not is_captcha:
            self._captcha_streak = 0
        if search.attempts > 1:
            self.progress.record_retry()

        if search.error or search.parse_result is None:
            if is_captcha:
                if Config.CAPTCHA_AUTO_SOLVE:
                    self.progress.set_message(
                        f"CAPTCHA on row {job.excel_row} — auto-solving…"
                    )
                elif Config.CAPTCHA_MANUAL_WAIT:
                    self.progress.set_message(
                        f"CAPTCHA on row {job.excel_row} — solve in browser, will retry later."
                    )
                    with self._failed_lock:
                        self._failed_for_retry.append(job)
                    return KeywordResult(
                        excel_row=job.excel_row,
                        keyword=job.keyword,
                        state=TaskState.FAILED.value,
                        local_pack_found="No",
                        business_count=0,
                        business_names="N/A",
                        error=search.error or "CAPTCHA — queued for retry",
                        attempts=search.attempts,
                        captcha=True,
                    )
                self._handle_captcha_backoff()
                if self._captcha_streak >= Config.CAPTCHA_STOP_AFTER_STREAK:
                    self._captcha_safety_stop = True
                    self._pause_event.clear()
                    error_logger.warning(
                        "Stopping pass after %s consecutive CAPTCHA pages.",
                        self._captcha_streak,
                    )
                    self.progress.set_message(
                        "Paused by safety guard after repeated CAPTCHA pages."
                    )
                    with self._failed_lock:
                        self._failed_for_retry.append(job)
                    return KeywordResult(
                        excel_row=job.excel_row,
                        keyword=job.keyword,
                        state=TaskState.FAILED.value,
                        local_pack_found="No",
                        business_count=0,
                        business_names="N/A",
                        error=(
                            search.error
                            or "Stopped after repeated Google CAPTCHA pages"
                        ),
                        attempts=search.attempts,
                        captcha=True,
                    )
            with self._failed_lock:
                self._failed_for_retry.append(job)
            return KeywordResult(
                excel_row=job.excel_row,
                keyword=job.keyword,
                state=TaskState.FAILED.value,
                local_pack_found="No",
                business_count=0,
                business_names="N/A",
                error=search.error or "Unknown parser failure",
                attempts=search.attempts,
                captcha=is_captcha,
            )

        try:
            validated = validate_parse_result(search.parse_result)
        except Exception as exc:  # noqa: BLE001
            error_logger.error("Validation error row %s: %s", job.excel_row, exc)
            with self._failed_lock:
                self._failed_for_retry.append(job)
            return KeywordResult(
                excel_row=job.excel_row,
                keyword=job.keyword,
                state=TaskState.FAILED.value,
                local_pack_found="No",
                business_count=0,
                business_names="N/A",
                error=f"Validation error: {exc}",
                attempts=search.attempts,
            )

        return KeywordResult(
            excel_row=job.excel_row,
            keyword=job.keyword,
            state=TaskState.COMPLETED.value,
            local_pack_found=validated.local_pack_found,
            business_count=validated.business_count,
            business_names=validated.business_names,
            attempts=search.attempts,
            processed_time=utc_now_iso(),
        )

    def _handle_captcha_backoff(self) -> None:
        self._captcha_streak += 1
        max_multiplier = max(1, Config.CAPTCHA_BACKOFF_MULTIPLIER_MAX)
        wait_s = Config.CAPTCHA_BACKOFF_SECONDS * min(
            self._captcha_streak,
            max_multiplier,
        )
        logger.warning("CAPTCHA — backing off %.1fs then continuing.", wait_s)
        self.progress.set_message(f"CAPTCHA backoff {wait_s:.0f}s…")
        self._interruptible_sleep(wait_s)
        # Always recycle after CAPTCHA — sticky challenge cookies poison the session
        try:
            self.browser_pool.recycle(clear_storage=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Browser recycle after CAPTCHA failed: %s", exc)
        self.progress.set_message(None)

    def _record_progress(self, result: KeywordResult) -> None:
        """Update live counters immediately (do not wait for Excel batch flush)."""
        if result.state == TaskState.COMPLETED.value:
            self.progress.record_success(
                local_pack_found=(result.local_pack_found == "Yes")
            )
        elif result.state == TaskState.SKIPPED.value:
            self.progress.record_skip()
        elif result.state in {TaskState.FAILED.value, TaskState.RETRYING.value}:
            if result.state == TaskState.FAILED.value:
                self.progress.record_failure()

    def _handle_written(self, result: KeywordResult) -> None:
        if result.state == TaskState.COMPLETED.value:
            logger.info(
                "Completed row %s: local_pack=%s count=%s",
                result.excel_row,
                result.local_pack_found,
                result.business_count,
            )
        elif result.state == TaskState.SKIPPED.value:
            logger.info("Skipped row %s", result.excel_row)
        else:
            logger.warning("Failed row %s: %s", result.excel_row, result.error)
        if self._on_result_committed:
            self._on_result_committed(result)

    def _next_batch_size(self) -> int:
        lo = max(1, min(Config.BATCH_KEYWORDS_MIN, Config.BATCH_KEYWORDS_MAX))
        hi = max(lo, max(Config.BATCH_KEYWORDS_MIN, Config.BATCH_KEYWORDS_MAX))
        return random.randint(lo, hi)

    def _keyword_cooldown(self, seconds: float, message: str) -> None:
        if seconds <= 0:
            return
        logger.info("Automatic keyword cooldown: %s for %.1fs.", message, seconds)
        self.progress.set_message(message)
        self.progress.set_current(message, None)
        self._interruptible_sleep(seconds)
        self.progress.set_message(None)
        logger.info("Automatic cooldown finished.")

    def _batch_cooldown(self, batch_count: int) -> None:
        if Config.BATCH_COOLDOWN_MAX_SECONDS <= 0:
            return
        lo = min(Config.BATCH_COOLDOWN_MIN_SECONDS, Config.BATCH_COOLDOWN_MAX_SECONDS)
        hi = max(Config.BATCH_COOLDOWN_MIN_SECONDS, Config.BATCH_COOLDOWN_MAX_SECONDS)
        wait_s = random.uniform(lo, hi)
        self._batches_completed += 1
        logger.info(
            "Batch complete (%s keywords). Cooling down %.1fs…",
            batch_count,
            wait_s,
        )
        self.progress.set_message(
            f"Batch pause {wait_s:.0f}s (every {batch_count} keywords)…"
        )
        self.progress.set_current(f"Cooling down {wait_s:.0f}s…", None)

        should_recycle = Config.BATCH_RECYCLE_BROWSER
        every_n = max(1, Config.BATCH_RECYCLE_EVERY_N)
        if every_n and self._batches_completed % every_n == 0:
            should_recycle = True
        if should_recycle:
            try:
                self.browser_pool.recycle()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Browser recycle during cooldown failed: %s", exc)

        self._interruptible_sleep(wait_s)
        self.progress.set_message(None)
        logger.info("Cooldown finished — next keyword batch.")

    def _apply_success_cooldown(self, success_count: int) -> None:
        if (
            Config.COOLDOWN_LONG_AFTER > 0
            and success_count > 0
            and success_count % Config.COOLDOWN_LONG_AFTER == 0
        ):
            wait_s = random.uniform(
                Config.COOLDOWN_LONG_SECONDS_MIN,
                Config.COOLDOWN_LONG_SECONDS_MAX,
            )
            self._keyword_cooldown(
                wait_s,
                f"Cooldown after {Config.COOLDOWN_LONG_AFTER} successful keywords",
            )
        elif (
            Config.COOLDOWN_SHORT_AFTER > 0
            and success_count > 0
            and success_count % Config.COOLDOWN_SHORT_AFTER == 0
        ):
            self._keyword_cooldown(
                Config.COOLDOWN_SHORT_SECONDS,
                f"Cooldown after {Config.COOLDOWN_SHORT_AFTER} successful keywords",
            )

    def _wait_if_paused(self) -> None:
        while not self._pause_event.is_set():
            if self._is_cancelled() or self._captcha_safety_stop:
                return
            self._pause_event.wait(timeout=0.2)

    def _interruptible_sleep(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end:
            if self._is_cancelled():
                return
            if not self._pause_event.is_set():
                self._wait_if_paused()
                continue
            remaining = end - time.monotonic()
            time.sleep(min(0.5, max(0.05, remaining)))
