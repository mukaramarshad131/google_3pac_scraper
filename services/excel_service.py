"""Excel read/write engine built on OpenPyXL with incremental, batched saves."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from config import Config
from services.logging_service import get_logger
from utils.helpers import normalize_header
from utils.validators import (
    ValidationError,
    detect_keyword_column,
    validate_keyword_column,
    validate_workbook_path,
    worksheet_has_data,
)

logger = get_logger("processing")


@dataclass
class WorkbookMeta:
    """Metadata describing an uploaded workbook and keyword column."""

    path: Path
    sheet_name: str
    headers: list[str]
    keyword_column: str
    keyword_column_index: int
    row_count: int
    sheets: list[str]


@dataclass
class KeywordRow:
    """A single keyword row to process."""

    excel_row: int  # 1-based Excel row number
    keyword: str
    index: int  # 0-based task index


class ExcelService:
    """Handles workbook inspection, column preparation, and batched writes."""

    def __init__(self) -> None:
        self._workbook: Workbook | None = None
        self._worksheet: Worksheet | None = None
        self._path: Path | None = None
        self._column_map: dict[str, int] = {}
        self._dirty = False
        self._lock = threading.RLock()

    @property
    def path(self) -> Path | None:
        return self._path

    def inspect(
        self,
        path: Path,
        sheet_name: str | None = None,
        keyword_column: str | None = None,
        keyword_column_index: int | None = None,
    ) -> WorkbookMeta:
        """Inspect a workbook and resolve the keyword column."""
        workbook = validate_workbook_path(path)
        try:
            sheet = self._resolve_sheet(workbook, sheet_name)
            headers = self._read_headers(sheet)
            row_count = self._count_data_rows(sheet)
            worksheet_has_data(headers, row_count)
            col_index, col_name = validate_keyword_column(
                headers,
                column_name=keyword_column,
                column_index=keyword_column_index,
            )
            return WorkbookMeta(
                path=path,
                sheet_name=sheet.title,
                headers=[str(h) if h is not None else "" for h in headers],
                keyword_column=col_name,
                keyword_column_index=col_index,
                row_count=row_count,
                sheets=[ws.title for ws in workbook.worksheets],
            )
        finally:
            workbook.close()

    def preview_columns(self, path: Path, sheet_name: str | None = None) -> dict[str, Any]:
        """Return sheet list, headers, and auto-detected keyword column for the UI."""
        workbook = validate_workbook_path(path)
        try:
            sheet = self._resolve_sheet(workbook, sheet_name)
            headers = self._read_headers(sheet)
            row_count = self._count_data_rows(sheet)
            detected_index, detected_name = detect_keyword_column(headers)
            return {
                "sheets": [ws.title for ws in workbook.worksheets],
                "sheet_name": sheet.title,
                "headers": [
                    {"index": idx, "name": str(h) if h is not None else f"Column {idx + 1}"}
                    for idx, h in enumerate(headers)
                ],
                "row_count": row_count,
                "detected_keyword_column": detected_name,
                "detected_keyword_column_index": detected_index,
            }
        finally:
            workbook.close()

    def open_for_processing(
        self,
        source_path: Path,
        output_path: Path,
        sheet_name: str,
        keyword_column_index: int,
    ) -> None:
        """Open (or copy) a workbook for processing and ensure result columns exist."""
        with self._lock:
            self.close()
            workbook = load_workbook(source_path, read_only=False, data_only=False)
            if output_path.resolve() != source_path.resolve():
                output_path.parent.mkdir(parents=True, exist_ok=True)
                workbook.save(output_path)
                workbook.close()
                workbook = load_workbook(output_path, read_only=False, data_only=False)

            if sheet_name not in workbook.sheetnames:
                workbook.close()
                raise ValidationError(f"Worksheet '{sheet_name}' not found.")

            worksheet = workbook[sheet_name]
            column_map = self._ensure_result_columns(worksheet)

            self._workbook = workbook
            self._worksheet = worksheet
            self._path = output_path
            self._column_map = column_map
            self._dirty = True
            self.save()
            logger.info(
                "Workbook opened for processing: %s (sheet=%s)",
                output_path,
                sheet_name,
            )

    def iter_keywords(
        self,
        path: Path | None = None,
        sheet_name: str | None = None,
        keyword_column_index: int | None = None,
        skip_rows: set[int] | None = None,
    ) -> Iterator[KeywordRow]:
        """Yield keyword rows; prefer streaming via ``iter_keywords_from`` for large files."""
        yield from self.iter_keywords_from(
            start_after_row=1,
            path=path,
            sheet_name=sheet_name,
            keyword_column_index=keyword_column_index,
            skip_rows=skip_rows,
            limit=None,
        )

    def iter_keywords_from(
        self,
        *,
        start_after_row: int = 1,
        path: Path | None = None,
        sheet_name: str | None = None,
        keyword_column_index: int | None = None,
        skip_rows: set[int] | None = None,
        limit: int | None = None,
    ) -> Iterator[KeywordRow]:
        """
        Stream keywords starting after ``start_after_row`` (1-based).

        Never materializes the full keyword list — critical for 100k–500k rows.
        """
        skip = skip_rows or set()
        # Stream in bounded chunks so 100k–500k jobs never load all keywords at once.
        cursor = start_after_row
        remaining = limit
        batch = Config.PRODUCER_BATCH_SIZE
        while True:
            take = batch if remaining is None else min(batch, remaining)
            chunk = self._fetch_keyword_chunk(
                start_after_row=cursor,
                path=path,
                sheet_name=sheet_name,
                keyword_column_index=keyword_column_index,
                skip_rows=skip,
                limit=take,
            )
            if not chunk:
                return
            for row in chunk:
                yield row
                cursor = row.excel_row
            if remaining is not None:
                remaining -= len(chunk)
                if remaining <= 0:
                    return

    def count_keywords(
        self,
        path: Path | None = None,
        sheet_name: str | None = None,
        keyword_column_index: int | None = None,
    ) -> int:
        """Count non-empty keyword cells without building a full task list."""
        count = 0
        with self._lock:
            if self._worksheet is not None and keyword_column_index is not None:
                worksheet = self._worksheet
                col = keyword_column_index + 1
                for excel_row in range(2, (worksheet.max_row or 1) + 1):
                    raw = worksheet.cell(row=excel_row, column=col).value
                    if raw is not None and str(raw).strip():
                        count += 1
                return count

        if path is None or sheet_name is None or keyword_column_index is None:
            raise ValidationError("Cannot count keywords — workbook not open.")

        for _ in self.iter_keywords(
            path=path,
            sheet_name=sheet_name,
            keyword_column_index=keyword_column_index,
        ):
            count += 1
        return count

    def write_result(
        self,
        excel_row: int,
        *,
        local_pack_found: str,
        business_count: int | str,
        business_names: str = "",
        status: str,
        error: str = "",
        processed_time: str = "",
    ) -> None:
        """Write result columns for a single Excel row (caller may defer save)."""
        with self._lock:
            if self._worksheet is None:
                raise RuntimeError("Workbook is not open for writing.")
            values = {
                "local_pack_found": local_pack_found,
                "business_count": business_count,
                "business_names": business_names,
                "status": status,
                "error": error,
                "processed_time": processed_time,
            }
            for key, value in values.items():
                col = self._column_map.get(key)
                if col is None:
                    continue
                self._worksheet.cell(row=excel_row, column=col, value=value)
            self._dirty = True

    def write_results_batch(self, rows: list[dict[str, Any]]) -> None:
        """Write many result rows under one lock — used by the Excel writer."""
        with self._lock:
            if self._worksheet is None:
                raise RuntimeError("Workbook is not open for writing.")
            for payload in rows:
                excel_row = int(payload["excel_row"])
                values = {
                    "local_pack_found": payload.get("local_pack_found", ""),
                    "business_count": payload.get("business_count", ""),
                    "business_names": payload.get("business_names", ""),
                    "status": payload.get("status", ""),
                    "error": payload.get("error", ""),
                    "processed_time": payload.get("processed_time", ""),
                }
                for key, value in values.items():
                    col = self._column_map.get(key)
                    if col is None:
                        continue
                    self._worksheet.cell(row=excel_row, column=col, value=value)
            if rows:
                self._dirty = True

    def read_results_table(
        self,
        path: Path,
        sheet_name: str,
        keyword_column_index: int,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Read keyword + result columns with optional pagination for large files."""
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            if sheet_name not in workbook.sheetnames:
                return []
            sheet = workbook[sheet_name]
            headers = [
                str(c.value).strip() if c.value is not None else ""
                for c in next(sheet.iter_rows(min_row=1, max_row=1))
            ]
            title_to_idx = {
                normalize_header(h): i for i, h in enumerate(headers) if h
            }
            result_keys = {
                key: title_to_idx.get(normalize_header(title))
                for key, title in Config.RESULT_COLUMNS.items()
            }

            rows: list[dict[str, Any]] = []
            skipped = 0
            for excel_row, row in enumerate(
                sheet.iter_rows(min_row=2, values_only=True), start=2
            ):
                if keyword_column_index >= len(row):
                    continue
                raw = row[keyword_column_index]
                keyword = str(raw).strip() if raw is not None else ""
                if not keyword:
                    continue
                if skipped < offset:
                    skipped += 1
                    continue

                def cell(key: str) -> Any:
                    idx = result_keys.get(key)
                    if idx is None or idx >= len(row):
                        return ""
                    value = row[idx]
                    return "" if value is None else value

                rows.append(
                    {
                        "row": excel_row,
                        "keyword": keyword,
                        "local_pack_found": cell("local_pack_found"),
                        "business_count": cell("business_count"),
                        "business_names": cell("business_names"),
                        "status": cell("status"),
                        "error": cell("error"),
                        "processed_time": cell("processed_time"),
                    }
                )
                if limit is not None and len(rows) >= limit:
                    break
            return rows
        finally:
            workbook.close()

    def save(self) -> None:
        """Persist the workbook if dirty."""
        with self._lock:
            if self._workbook is None or self._path is None:
                return
            if not self._dirty:
                return
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._workbook.save(self._path)
            self._dirty = False
            logger.debug("Workbook saved: %s", self._path)

    def force_save(self) -> None:
        """Force a workbook save regardless of dirty flag."""
        with self._lock:
            if self._workbook is None or self._path is None:
                return
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._workbook.save(self._path)
            self._dirty = False
            logger.info("Workbook force-saved: %s", self._path)

    def close(self) -> None:
        """Save and close the open workbook."""
        with self._lock:
            try:
                if self._dirty and self._workbook is not None and self._path is not None:
                    self._path.parent.mkdir(parents=True, exist_ok=True)
                    self._workbook.save(self._path)
                    self._dirty = False
            finally:
                if self._workbook is not None:
                    self._workbook.close()
                self._workbook = None
                self._worksheet = None
                self._path = None
                self._column_map = {}
                self._dirty = False

    def summarize_with_pandas(self, path: Path, sheet_name: str) -> dict[str, Any]:
        """Optional Pandas-backed summary for completed workbooks."""
        import pandas as pd

        frame = pd.read_excel(path, sheet_name=sheet_name, engine="openpyxl")
        status_col = Config.RESULT_COLUMNS["status"]
        local_col = Config.RESULT_COLUMNS["local_pack_found"]
        summary: dict[str, Any] = {
            "rows": int(len(frame)),
            "columns": list(frame.columns.astype(str)),
        }
        if status_col in frame.columns:
            summary["status_counts"] = {
                str(k): int(v) for k, v in frame[status_col].fillna("").value_counts().items()
            }
        if local_col in frame.columns:
            summary["local_pack_yes"] = int((frame[local_col] == "Yes").sum())
        return summary

    def _fetch_keyword_chunk(
        self,
        *,
        start_after_row: int,
        path: Path | None,
        sheet_name: str | None,
        keyword_column_index: int | None,
        skip_rows: set[int],
        limit: int | None,
    ) -> list[KeywordRow]:
        """Read a bounded keyword chunk under a short lock (or read-only stream)."""
        rows: list[KeywordRow] = []
        index = 0

        with self._lock:
            if self._worksheet is not None and keyword_column_index is not None:
                worksheet = self._worksheet
                col = keyword_column_index + 1
                max_row = worksheet.max_row or 1
                start = max(2, start_after_row + 1)
                for excel_row in range(start, max_row + 1):
                    raw = worksheet.cell(row=excel_row, column=col).value
                    keyword = str(raw).strip() if raw is not None else ""
                    if not keyword:
                        continue
                    if excel_row in skip_rows:
                        index += 1
                        continue
                    rows.append(
                        KeywordRow(excel_row=excel_row, keyword=keyword, index=index)
                    )
                    index += 1
                    if limit is not None and len(rows) >= limit:
                        break
                return rows

        if path is None or sheet_name is None or keyword_column_index is None:
            raise ValidationError("Workbook is not open and no path was provided.")

        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            worksheet = workbook[sheet_name]
            col = keyword_column_index
            for excel_row, row in enumerate(
                worksheet.iter_rows(min_row=2, values_only=True), start=2
            ):
                if excel_row <= start_after_row:
                    continue
                if col >= len(row):
                    continue
                raw = row[col]
                keyword = str(raw).strip() if raw is not None else ""
                if not keyword:
                    continue
                if excel_row in skip_rows:
                    index += 1
                    continue
                rows.append(
                    KeywordRow(excel_row=excel_row, keyword=keyword, index=index)
                )
                index += 1
                if limit is not None and len(rows) >= limit:
                    break
            return rows
        finally:
            workbook.close()

    def _resolve_sheet(self, workbook: Workbook, sheet_name: str | None) -> Worksheet:
        if sheet_name:
            if sheet_name not in workbook.sheetnames:
                raise ValidationError(f"Worksheet '{sheet_name}' not found.")
            return workbook[sheet_name]
        return workbook.worksheets[0]

    def _read_headers(self, sheet: Worksheet) -> list[Any]:
        row = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), None)
        if row is None:
            return []
        headers = list(row)
        while headers and (headers[-1] is None or str(headers[-1]).strip() == ""):
            headers.pop()
        return headers

    def _count_data_rows(self, sheet: Worksheet) -> int:
        count = 0
        for row in sheet.iter_rows(min_row=2, values_only=True):
            if any(cell is not None and str(cell).strip() for cell in row):
                count += 1
        return count

    def _ensure_result_columns(self, worksheet: Worksheet) -> dict[str, int]:
        """Append missing result columns and return key -> 1-based column index map."""
        headers = self._read_headers(worksheet)
        normalized_to_index = {
            normalize_header(h): idx + 1 for idx, h in enumerate(headers) if h is not None
        }
        column_map: dict[str, int] = {}
        next_col = len(headers) + 1

        for key, title in Config.RESULT_COLUMNS.items():
            existing = normalized_to_index.get(normalize_header(title))
            if existing:
                column_map[key] = existing
            else:
                worksheet.cell(row=1, column=next_col, value=title)
                column_map[key] = next_col
                next_col += 1
                self._dirty = True
        return column_map
