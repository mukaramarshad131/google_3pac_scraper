"""Input validation helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.workbook.workbook import Workbook

from config import Config
from utils.constants import XLSX_MIME_TYPES
from utils.helpers import normalize_header


class ValidationError(Exception):
    """Raised when uploaded input fails validation."""


def allowed_file(filename: str | None) -> bool:
    """Return True when the filename has an allowed extension."""
    if not filename or "." not in filename:
        return False
    extension = filename.rsplit(".", 1)[-1].lower()
    return extension in Config.ALLOWED_EXTENSIONS


def validate_upload_meta(filename: str | None, content_type: str | None = None) -> None:
    """Validate upload metadata before saving the file."""
    if not filename:
        raise ValidationError("No file was selected.")
    if not allowed_file(filename):
        raise ValidationError("Only .xlsx Excel workbooks are supported.")
    if content_type and content_type not in XLSX_MIME_TYPES:
        pass


def validate_workbook_path(path: Path) -> Workbook:
    """Load and validate that a path points to a readable .xlsx workbook."""
    if not path.exists():
        raise ValidationError(f"File does not exist: {path}")
    if path.suffix.lower() != ".xlsx":
        raise ValidationError("File must have a .xlsx extension.")
    try:
        workbook = load_workbook(path, read_only=False, data_only=False)
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(f"Unable to open workbook: {exc}") from exc
    if not workbook.worksheets:
        workbook.close()
        raise ValidationError("Workbook does not contain any worksheets.")
    return workbook


def detect_keyword_column(headers: list[Any]) -> tuple[int | None, str | None]:
    """
    Auto-detect the keyword column index (0-based) and header name.

    Preference: exact keyword-like headers, then geo headers, then first non-empty.
    """
    normalized = [(idx, normalize_header(header)) for idx, header in enumerate(headers)]
    candidates = [normalize_header(c) for c in Config.DEFAULT_KEYWORD_COLUMN_CANDIDATES]

    for candidate in candidates:
        for idx, header in normalized:
            if header == candidate:
                original = headers[idx]
                return idx, str(original).strip() if original is not None else header

    for candidate in candidates:
        for idx, header in normalized:
            if candidate and candidate in header:
                original = headers[idx]
                return idx, str(original).strip() if original is not None else header

    # Fallback: first non-empty header so processing never blocks on mapping UI
    for idx, header in normalized:
        if header:
            original = headers[idx]
            return idx, str(original).strip() if original is not None else f"Column {idx + 1}"

    return None, None


def validate_keyword_column(
    headers: list[Any], column_name: str | None = None, column_index: int | None = None
) -> tuple[int, str]:
    """
    Resolve and validate the keyword column.

    Preference order: explicit index, explicit name, auto-detect (with first-column fallback).
    """
    if column_index is not None:
        if column_index < 0 or column_index >= len(headers):
            raise ValidationError("Selected keyword column index is out of range.")
        header = headers[column_index]
        name = str(header).strip() if header is not None else f"Column {column_index + 1}"
        return column_index, name

    if column_name:
        target = normalize_header(column_name)
        for idx, header in enumerate(headers):
            if normalize_header(header) == target:
                return idx, str(header).strip() if header is not None else column_name
        raise ValidationError(f"Keyword column '{column_name}' was not found.")

    detected_index, detected_name = detect_keyword_column(headers)
    if detected_index is None or detected_name is None:
        raise ValidationError(
            "Could not auto-detect a keyword column. Ensure the first row has headers."
        )
    return detected_index, detected_name


def worksheet_has_data(headers: list[Any], row_count: int) -> None:
    """Ensure the worksheet has usable headers and at least one data row."""
    if not any(h is not None and str(h).strip() for h in headers):
        raise ValidationError("The selected worksheet does not contain a header row.")
    if row_count <= 0:
        raise ValidationError("The selected worksheet does not contain any keyword rows.")
