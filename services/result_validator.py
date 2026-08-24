"""Result validation for Local Pack scrape outputs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from services.parser_service import LocalPackParseResult


@dataclass
class ValidatedResult:
    """Normalized, validated scrape result ready for Excel."""

    local_pack_found: str
    business_count: int
    business_names: str
    status: str
    error: str = ""
    warnings: list[str] | None = None


def validate_parse_result(parse: LocalPackParseResult) -> ValidatedResult:
    """
    Normalize parser output into consistent Excel-ready values.

    Rules:
    - Yes ⇒ ≥1 business name; count = number of names
    - No  ⇒ count 0 and Business Names = ``N/A``
    """
    warnings: list[str] = []
    names = _clean_names(parse.business_names)
    found = bool(parse.local_pack_found)

    if found and not names:
        warnings.append("Local pack claimed without names — recorded as No")
        found = False

    if found and names:
        count = len(names)
        if parse.business_count and parse.business_count != count:
            warnings.append(
                f"Count adjusted from {parse.business_count} to {count} to match names"
            )
        names_text = "; ".join(names)
    else:
        count = 0
        names = []
        found = False
        names_text = "N/A"

    return ValidatedResult(
        local_pack_found="Yes" if found else "No",
        business_count=count,
        business_names=names_text,
        status="Completed",
        error="",
        warnings=warnings or None,
    )


def validate_row_dict(row: dict[str, Any]) -> list[str]:
    """Return validation issues for a results-table row (empty list = OK)."""
    issues: list[str] = []
    status = str(row.get("status") or "").strip()
    found = str(row.get("local_pack_found") or "").strip()
    names = str(row.get("business_names") or "").strip()
    try:
        count = int(row.get("business_count") or 0)
    except (TypeError, ValueError):
        count = -1
        issues.append("Business Count is not numeric")

    if status == "Completed":
        if found not in {"Yes", "No"}:
            issues.append("Local Pack Found must be Yes or No")
        if found == "Yes" and count < 1:
            issues.append("Yes requires Business Count >= 1")
        if found == "No" and count != 0:
            issues.append("No requires Business Count 0")
        if found == "No" and names and names.upper() != "N/A":
            issues.append("No should use Business Names = N/A")
        if found == "Yes" and (not names or names.upper() == "N/A"):
            issues.append("Yes requires Business Names")
        if found == "Yes" and names and names.upper() != "N/A":
            name_count = len([n for n in names.split(";") if n.strip()])
            if name_count and name_count != count:
                issues.append("Business Count does not match Business Names")
    return issues


def _clean_names(names: list[str] | None) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in names or []:
        name = " ".join(str(raw).split()).strip()
        if len(name) < 2 or len(name) > 120:
            continue
        key = name.lower()
        if key in seen:
            continue
        if key in {"sponsored", "ad", "ads", "map", "directions", "website", "call"}:
            continue
        if name.startswith(('"', "'", "“", "”")) and len(name) > 12:
            continue
        if re.search(r"\b(reviews?|ratings?|stars?)\b", name, re.I):
            continue
        seen.add(key)
        cleaned.append(name)
        if len(cleaned) >= 10:
            break
    return cleaned
