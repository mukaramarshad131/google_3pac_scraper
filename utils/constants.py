"""Shared application constants."""

from __future__ import annotations

from enum import Enum


class TaskState(str, Enum):
    """Lifecycle states for a keyword processing task."""

    PENDING = "Pending"
    RUNNING = "Running"
    COMPLETED = "Completed"
    FAILED = "Failed"
    SKIPPED = "Skipped"
    RETRYING = "Retrying"


class JobState(str, Enum):
    """Lifecycle states for a processing job."""

    IDLE = "Idle"
    QUEUED = "Queued"
    RUNNING = "Running"
    PAUSED = "Paused"
    COMPLETED = "Completed"
    CANCELLED = "Cancelled"
    FAILED = "Failed"


class LocalPackResult:
    """String constants written to the Excel result columns."""

    YES = "Yes"
    NO = "No"
    UNKNOWN = "Unknown"


XLSX_MIME_TYPES = {
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/octet-stream",
}

EMPTY_STATS = {
    "total": 0,
    "processed": 0,
    "remaining": 0,
    "failures": 0,
    "retries": 0,
    "skipped": 0,
    "local_pack_found": 0,
    "progress_percent": 0.0,
    "average_speed": 0.0,
    "elapsed_seconds": 0.0,
    "estimated_remaining_seconds": None,
    "current_keyword": None,
    "current_row": None,
    "status": JobState.IDLE.value,
    "message": None,
    "batch_size": None,
    "batch_progress": 0,
}

# Consent / cookie banners (AU + global)
CONSENT_BUTTON_SELECTORS: tuple[str, ...] = (
    "button#L2AGLb",
    "button[aria-label='Accept all']",
    "button[aria-label='I agree']",
    "button[aria-label='Accept all cookies']",
    "form[action*='consent'] button",
    "button:has-text('Accept all')",
    "button:has-text('I agree')",
    "button:has-text('Accept')",
)

# DOM extraction runs in-page; these selectors are used as fallbacks
LOCAL_PACK_NAME_SELECTORS: tuple[str, ...] = (
    "div.VkpGBb div[role='heading']",
    "div.VkpGBb .qBF1Pd",
    "div.VkpGBb .OSrXXb",
    "div.VkpGBb a.vwVdIc",
    "div.rllt__details div[role='heading']",
    "div.dbg0pd",
    "div.cXedhc .OSrXXb",
    "div.Nv2PK .qBF1Pd",
    "a[data-cid] .OSrXXb",
    "div[data-local-attribute] div[role='heading']",
)
