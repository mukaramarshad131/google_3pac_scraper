"""General helper utilities."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> datetime:
    """Return the current UTC datetime."""
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    """Return the current UTC timestamp as an ISO-8601 string."""
    return utc_now().isoformat()


def utc_now_display() -> str:
    """Return a human-readable UTC timestamp."""
    return utc_now().strftime("%Y-%m-%d %H:%M:%S UTC")


def generate_job_id() -> str:
    """Generate a unique job identifier."""
    return uuid.uuid4().hex


def safe_filename(filename: str) -> str:
    """Sanitize a filename for safe filesystem storage."""
    name = Path(filename).name
    name = re.sub(r"[^\w.\- ]+", "_", name, flags=re.UNICODE)
    name = re.sub(r"\s+", "_", name.strip())
    return name or f"upload_{uuid.uuid4().hex}.xlsx"


def normalize_header(value: Any) -> str:
    """Normalize a worksheet header cell for comparison."""
    if value is None:
        return ""
    text = str(value).strip().lower()
    text = re.sub(r"[\s_]+", " ", text)
    return text


def format_duration(seconds: float | None) -> str:
    """Format a duration in seconds as Hh Mm Ss."""
    if seconds is None or seconds < 0:
        return "—"
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def percent(processed: int, total: int) -> float:
    """Compute a percentage rounded to two decimals."""
    if total <= 0:
        return 0.0
    return round((processed / total) * 100.0, 2)


def ensure_parent(path: Path) -> Path:
    """Ensure the parent directory of a path exists."""
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def truncate(text: str | None, limit: int = 120) -> str:
    """Truncate text for UI display."""
    if not text:
        return ""
    text = str(text).strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"
