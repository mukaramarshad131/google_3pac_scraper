"""Keyword job orchestration — thin facade over the producer-consumer pipeline."""

from __future__ import annotations

import threading
import time
import traceback
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config import Config
from services.checkpoint_service import CheckpointService
from services.excel_service import ExcelService
from services.logging_service import get_logger
from services.pipeline.browser_pool import BrowserPool
from services.pipeline.models import KeywordResult
from services.pipeline.orchestrator import PipelineOrchestrator
from services.pipeline.thread_local_browser_pool import ThreadLocalBrowserPool
from services.playwright_service import PlaywrightService
from services.progress_service import ProgressService
from services.result_validator import validate_row_dict
from services.search_provider import SearchProvider, build_search_provider
from utils.constants import JobState, TaskState
from utils.helpers import generate_job_id, utc_now_iso

logger = get_logger("processing")
perf_logger = get_logger("performance")
error_logger = get_logger("errors")


@dataclass
class Task:
    """Lightweight recent-task snapshot for UI / diagnostics (not the full job)."""

    id: str
    excel_row: int
    keyword: str
    state: str = TaskState.PENDING.value
    attempts: int = 0
    error: str | None = None
    local_pack_found: str | None = None
    business_count: int | None = None
    business_names: str | None = None
    finished_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "excel_row": self.excel_row,
            "keyword": self.keyword,
            "state": self.state,
            "attempts": self.attempts,
            "error": self.error,
            "local_pack_found": self.local_pack_found,
            "business_count": self.business_count,
            "business_names": self.business_names,
            "finished_at": self.finished_at,
        }


@dataclass
class Job:
    """A processing job spanning an entire workbook."""

    id: str
    source_path: str
    output_path: str
    sheet_name: str
    keyword_column: str
    keyword_column_index: int
    state: str = JobState.IDLE.value
    created_at: str = field(default_factory=utc_now_iso)
    total_keywords: int = 0
    completed_rows: list[int] = field(default_factory=list)
    failed_rows: list[int] = field(default_factory=list)
    filename: str = ""
    # Ring buffer of recent tasks only — avoids O(N) RAM on huge files
    recent_tasks: deque[Task] = field(default_factory=lambda: deque(maxlen=200))

    @property
    def tasks(self) -> list[Task]:
        """Compatibility alias for older UI code expecting ``job.tasks``."""
        return list(self.recent_tasks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source_path": self.source_path,
            "output_path": self.output_path,
            "sheet_name": self.sheet_name,
            "keyword_column": self.keyword_column,
            "keyword_column_index": self.keyword_column_index,
            "state": self.state,
            "created_at": self.created_at,
            "filename": self.filename,
            "task_count": self.total_keywords,
            "completed_rows": list(self.completed_rows),
            "failed_rows": list(self.failed_rows),
        }


class QueueService:
    """
    Application-layer job controller.

    Public API (create/start/pause/resume/cancel) is unchanged for Flask routes.
    Internally runs:

        Excel Reader → Job Queue → Worker Pool → Result Queue → Excel Writer
    """

    def __init__(
        self,
        excel_service: ExcelService | None = None,
        playwright_service: PlaywrightService | None = None,
        progress_service: ProgressService | None = None,
        checkpoint_service: CheckpointService | None = None,
        search_provider: SearchProvider | None = None,
    ) -> None:
        self.excel = excel_service or ExcelService()
        self.playwright = playwright_service or PlaywrightService()
        self.progress = progress_service or ProgressService()
        self.checkpoints = checkpoint_service or CheckpointService()
        self.search = search_provider or build_search_provider(self.playwright)
        if Config.WORKER_COUNT > 1:
            self.browser_pool: BrowserPool | ThreadLocalBrowserPool = (
                ThreadLocalBrowserPool()
            )
        else:
            self.browser_pool = BrowserPool(self.search)

        self._lock = threading.RLock()
        self._job: Job | None = None
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._cancel_flag = False
        self._worker_thread: threading.Thread | None = None
        self._since_checkpoint = 0
        self._completed_set: set[int] = set()
        self._failed_set: set[int] = set()

    def get_job(self) -> Job | None:
        with self._lock:
            return self._job

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            job = self._job
            progress = self.progress.snapshot()
            return {
                "job": job.to_dict() if job else None,
                "progress": progress,
                "has_active_job": job is not None
                and job.state
                in {
                    JobState.RUNNING.value,
                    JobState.PAUSED.value,
                    JobState.QUEUED.value,
                },
                "pipeline": {
                    "job_queue_max": Config.JOB_QUEUE_MAXSIZE,
                    "result_queue_max": Config.RESULT_QUEUE_MAXSIZE,
                    "excel_write_batch": Config.EXCEL_WRITE_BATCH_SIZE,
                    "workers": Config.WORKER_COUNT,
                },
            }

    def create_job(
        self,
        source_path: Path,
        output_path: Path,
        sheet_name: str,
        keyword_column: str,
        keyword_column_index: int,
        filename: str = "",
        resume_completed_rows: list[int] | None = None,
        job_id: str | None = None,
    ) -> Job:
        """Open workbook and count keywords without materializing every Task."""
        with self._lock:
            if self._job and self._job.state in {
                JobState.RUNNING.value,
                JobState.PAUSED.value,
                JobState.QUEUED.value,
            }:
                raise RuntimeError(
                    "A job is already in progress. Cancel or wait for it to finish."
                )

            completed = set(resume_completed_rows or [])
            self.excel.open_for_processing(
                source_path=source_path,
                output_path=output_path,
                sheet_name=sheet_name,
                keyword_column_index=keyword_column_index,
            )

            total = self.excel.count_keywords(
                path=output_path,
                sheet_name=sheet_name,
                keyword_column_index=keyword_column_index,
            )

            job = Job(
                id=job_id or generate_job_id(),
                source_path=str(source_path),
                output_path=str(output_path),
                sheet_name=sheet_name,
                keyword_column=keyword_column,
                keyword_column_index=keyword_column_index,
                state=JobState.QUEUED.value,
                total_keywords=total,
                completed_rows=sorted(completed),
                filename=filename,
            )
            self._job = job
            self._cancel_flag = False
            self._pause_event.set()
            self._since_checkpoint = 0
            self._completed_set = set(completed)
            self._failed_set = set()

            already_done = len(completed)
            self.progress.start(total=total)
            for _ in range(already_done):
                self.progress.record_success(local_pack_found=False)
            self.progress.set_status(JobState.QUEUED.value)

            logger.info(
                "Job %s created with %s keywords (%s already completed) — streaming mode.",
                job.id,
                total,
                already_done,
            )
            return job

    def start(self) -> Job:
        with self._lock:
            job = self._require_job()
            if job.state == JobState.RUNNING.value:
                return job
            if job.state in {JobState.COMPLETED.value, JobState.CANCELLED.value}:
                raise RuntimeError(f"Cannot start a job in state {job.state}.")
            if job.state == JobState.FAILED.value:
                logger.info("Restarting previously failed job %s.", job.id)

            self._cancel_flag = False
            self._pause_event.set()
            job.state = JobState.RUNNING.value
            self.progress.set_status(JobState.RUNNING.value)

            if self._worker_thread is None or not self._worker_thread.is_alive():
                self._worker_thread = threading.Thread(
                    target=self._run_worker,
                    name=f"job-pipeline-{job.id}",
                    daemon=True,
                )
                self._worker_thread.start()
            logger.info("Job %s started (pipeline mode).", job.id)
            return job

    def pause(self) -> Job:
        with self._lock:
            job = self._require_job()
            if job.state != JobState.RUNNING.value:
                raise RuntimeError("Only a running job can be paused.")
            self._pause_event.clear()
            job.state = JobState.PAUSED.value
            self.progress.set_status(JobState.PAUSED.value)
            self._checkpoint(force=True)
            logger.info("Job %s paused.", job.id)
            return job

    def resume(self) -> Job:
        with self._lock:
            job = self._require_job()
            if job.state != JobState.PAUSED.value:
                raise RuntimeError("Only a paused job can be resumed.")
            self._cancel_flag = False
            self._pause_event.set()
            job.state = JobState.RUNNING.value
            self.progress.set_status(JobState.RUNNING.value)
            if self._worker_thread is None or not self._worker_thread.is_alive():
                self._worker_thread = threading.Thread(
                    target=self._run_worker,
                    name=f"job-pipeline-{job.id}",
                    daemon=True,
                )
                self._worker_thread.start()
            logger.info("Job %s resumed.", job.id)
            return job

    def cancel(self) -> Job:
        with self._lock:
            job = self._require_job()
            self._cancel_flag = True
            self._pause_event.set()
            job.state = JobState.CANCELLED.value
            self.progress.set_status(JobState.CANCELLED.value)
            self._checkpoint(force=True)
            logger.info("Job %s cancelled.", job.id)
            return job

    def resume_from_checkpoint(self, job_id: str) -> Job:
        data = self.checkpoints.load(job_id)
        if not data:
            raise RuntimeError(f"No checkpoint found for job {job_id}.")

        source = Path(data["workbook_path"])
        output = Path(data["output_path"])
        open_source = output if output.exists() else source
        if not open_source.exists():
            raise RuntimeError("Checkpoint workbook file is missing on disk.")

        job = self.create_job(
            source_path=open_source,
            output_path=output,
            sheet_name=data["sheet_name"],
            keyword_column=data["keyword_column"],
            keyword_column_index=int(data["keyword_column_index"]),
            filename=Path(output).name,
            resume_completed_rows=list(data.get("completed_rows") or []),
            job_id=job_id,
        )
        failed = list(data.get("failed_rows") or [])
        with self._lock:
            job.failed_rows = failed
            self._failed_set = set(failed)
        if data.get("progress"):
            snapshot = dict(data["progress"])
            snapshot["status"] = JobState.QUEUED.value
            self.progress.restore(snapshot)
        logger.info("Job %s restored from checkpoint.", job_id)
        return job

    def _run_worker(self) -> None:
        job = self._job
        if job is None:
            return
        started = time.monotonic()
        try:
            orchestrator = PipelineOrchestrator(
                excel=self.excel,
                browser_pool=self.browser_pool,
                progress=self.progress,
                pause_event=self._pause_event,
                is_cancelled=lambda: self._cancel_flag,
                on_result_committed=self._on_result_committed,
                on_checkpoint_tick=self._on_writer_flush,
            )
            orchestrator.run(
                output_path=Path(job.output_path),
                sheet_name=job.sheet_name,
                keyword_column_index=job.keyword_column_index,
                skip_rows=set(self._completed_set),
                worker_count=Config.WORKER_COUNT,
            )

            with self._lock:
                if self._cancel_flag:
                    job.state = JobState.CANCELLED.value
                    self.progress.set_status(JobState.CANCELLED.value)
                elif not self._pause_event.is_set():
                    job.state = JobState.PAUSED.value
                    self.progress.set_status(JobState.PAUSED.value)
                else:
                    job.state = JobState.COMPLETED.value
                    self.progress.set_status(JobState.COMPLETED.value)
                    self.progress.set_current(None, None)
                    self.progress.set_message(None)

            self._validate_sample()
            self._checkpoint(force=True)
        except Exception as exc:  # noqa: BLE001
            error_logger.error(
                "Pipeline worker crashed: %s\n%s",
                exc,
                traceback.format_exc(),
            )
            with self._lock:
                if self._job:
                    self._job.state = JobState.FAILED.value
                self.progress.set_status(JobState.FAILED.value)
        finally:
            keep_alive = bool(
                self._job and self._job.state == JobState.PAUSED.value
            )
            try:
                self.browser_pool.stop(keep_alive=keep_alive)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Browser pool stop: %s", exc)
            try:
                if not keep_alive:
                    self.excel.force_save()
            except Exception as exc:  # noqa: BLE001
                error_logger.error("Final workbook save failed: %s", exc)
            perf_logger.info(
                "Job %s pipeline cycle finished in %.2fs (state=%s, workers=%s).",
                job.id if job else "?",
                time.monotonic() - started,
                job.state if job else "?",
                Config.WORKER_COUNT,
            )

    def _on_result_committed(self, result: KeywordResult) -> None:
        with self._lock:
            job = self._job
            if job is None:
                return
            self._completed_set.add(result.excel_row)
            job.completed_rows = sorted(self._completed_set)
            if result.state == TaskState.FAILED.value:
                self._failed_set.add(result.excel_row)
                job.failed_rows = sorted(self._failed_set)
            task = Task(
                id=str(result.excel_row),
                excel_row=result.excel_row,
                keyword=result.keyword,
                state=result.state,
                attempts=result.attempts,
                error=result.error or None,
                local_pack_found=result.local_pack_found or None,
                business_count=(
                    int(result.business_count)
                    if isinstance(result.business_count, int)
                    else None
                ),
                business_names=result.business_names or None,
                finished_at=result.processed_time,
            )
            job.recent_tasks.append(task)
            self._since_checkpoint += 1

    def _on_writer_flush(self) -> None:
        if self._since_checkpoint >= Config.CHECKPOINT_INTERVAL:
            self._checkpoint(force=True)

    def _validate_sample(self) -> None:
        """Validate a sample of written rows — avoid loading entire huge workbooks."""
        job = self._job
        if job is None:
            return
        try:
            rows = self.excel.read_results_table(
                path=Path(job.output_path),
                sheet_name=job.sheet_name,
                keyword_column_index=job.keyword_column_index,
                limit=500,
            )
            issue_count = 0
            for row in rows:
                issues = validate_row_dict(row)
                if issues:
                    issue_count += len(issues)
            if issue_count:
                logger.warning(
                    "Sample workbook validation found %s issue(s) in first %s rows.",
                    issue_count,
                    len(rows),
                )
            else:
                logger.info(
                    "Sample workbook validation passed (%s rows checked).",
                    len(rows),
                )
        except Exception as exc:  # noqa: BLE001
            error_logger.error("Workbook validation failed: %s", exc)

    def _checkpoint(self, force: bool = False) -> None:
        with self._lock:
            job = self._job
            if job is None:
                return
            if not force and self._since_checkpoint < Config.CHECKPOINT_INTERVAL:
                return
            try:
                self.excel.save()
                if Config.CHECKPOINT_SLIM:
                    queue_state = {
                        "state": job.state,
                        "total_keywords": job.total_keywords,
                        "recent_tasks": [t.to_dict() for t in list(job.recent_tasks)[-50:]],
                    }
                else:
                    queue_state = {
                        "state": job.state,
                        "tasks": [t.to_dict() for t in job.recent_tasks],
                    }
                progress = self.progress.snapshot()
                completed = sorted(self._completed_set)
                self.checkpoints.save(
                    job.id,
                    queue_state=queue_state,
                    progress=progress,
                    workbook_path=job.source_path,
                    output_path=job.output_path,
                    keyword_column=job.keyword_column,
                    keyword_column_index=job.keyword_column_index,
                    sheet_name=job.sheet_name,
                    completed_rows=completed,
                    failed_rows=sorted(self._failed_set),
                    extra={
                        "filename": job.filename,
                        "current_row": progress.get("current_row"),
                        "statistics": {
                            "processed": progress.get("processed"),
                            "failures": progress.get("failures"),
                            "retries": progress.get("retries"),
                            "local_pack_found": progress.get("local_pack_found"),
                        },
                    },
                )
                self._since_checkpoint = 0
            except Exception as exc:  # noqa: BLE001
                error_logger.error("Checkpoint failed: %s", exc)

    def _require_job(self) -> Job:
        if self._job is None:
            raise RuntimeError("No active job.")
        return self._job
