"""Helpers for building Google search queries from Excel cells."""

from __future__ import annotations

from config import Config


def extract_locality(raw_keyword: str) -> str:
    """Return suburb/locality text before ``KEYWORD_SUFFIX`` is applied."""
    text = " ".join(str(raw_keyword or "").split()).strip()
    if not text:
        return ""
    suffix = (Config.KEYWORD_SUFFIX or "").strip()
    if suffix and text.casefold().endswith(suffix.casefold()):
        return text[: -len(suffix)].strip()
    return text


def build_search_query(raw_keyword: str) -> str:
    """
    Build the Google query from an Excel cell.

    NSW locality sheets store suburb names only (e.g. ``Sydney``). For Fletch Law
    Local Pack research we append ``KEYWORD_SUFFIX`` (default ``Family Lawyer``)
    unless the cell already contains that phrase.
    """
    text = " ".join(str(raw_keyword or "").split()).strip()
    if not text:
        return ""
    suffix = (Config.KEYWORD_SUFFIX or "").strip()
    if not suffix:
        return text
    if suffix.lower() in text.lower():
        return text
    return f"{text} {suffix}".strip()
