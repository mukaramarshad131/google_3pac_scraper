"""Pipeline data models for producer-consumer processing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from utils.constants import TaskState
from utils.helpers import utc_now_iso


@dataclass(slots=True)
class KeywordJob:
    """One keyword unit of work (lightweight — safe for large queues)."""

    excel_row: int
    keyword: str
    locality: str = ""
    attempts: int = 0
    state: str = TaskState.PENDING.value

    @property
    def id(self) -> str:
        return str(self.excel_row)


@dataclass(slots=True)
class KeywordResult:
    """Completed search outcome destined for the Excel writer."""

    excel_row: int
    keyword: str
    state: str
    local_pack_found: str = ""
    business_count: int | str = ""
    business_names: str = ""
    error: str = ""
    attempts: int = 1
    captcha: bool = False
    processed_time: str = field(default_factory=utc_now_iso)

    def to_excel_kwargs(self) -> dict[str, Any]:
        return {
            "excel_row": self.excel_row,
            "local_pack_found": self.local_pack_found,
            "business_count": self.business_count,
            "business_names": self.business_names,
            "status": self.state,
            "error": self.error,
            "processed_time": self.processed_time,
        }


# Queue sentinels — use object identity, never enqueue these as real work.
SENTINEL_JOB = object()
SENTINEL_RESULT = object()
