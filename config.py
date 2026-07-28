"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(value: str | None, default: int) -> int:
    try:
        return int(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _float(value: str | None, default: float) -> float:
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


class Config:
    """Central configuration for Google Local Pack Analyzer (Fletch Law / AU)."""

    # Flask
    SECRET_KEY: str = os.getenv("SECRET_KEY", "change-me-in-production")
    DEBUG: bool = _bool(os.getenv("DEBUG"), False)
    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = _int(os.getenv("PORT"), 5000)

    # Paths
    BASE_DIR: Path = BASE_DIR
    UPLOAD_FOLDER: Path = Path(os.getenv("UPLOAD_FOLDER", str(BASE_DIR / "uploads")))
    OUTPUT_FOLDER: Path = Path(os.getenv("OUTPUT_FOLDER", str(BASE_DIR / "output")))
    LOG_FOLDER: Path = Path(os.getenv("LOG_FOLDER", str(BASE_DIR / "logs")))
    CHECKPOINT_FOLDER: Path = Path(
        os.getenv("CHECKPOINT_FOLDER", str(BASE_DIR / "checkpoints"))
    )

    # Upload limits
    MAX_CONTENT_LENGTH: int = _int(
        os.getenv("MAX_CONTENT_LENGTH"), 200 * 1024 * 1024
    )
    ALLOWED_EXTENSIONS: set[str] = {"xlsx"}

    # Processing / pipeline
    # Playwright: keep WORKER_COUNT=1 (sync API is single-thread bound).
    # API providers (serpapi/places): raise WORKER_COUNT for parallel HTTP.
    WORKER_COUNT: int = _int(os.getenv("WORKER_COUNT"), 1)
    BATCH_SIZE: int = _int(os.getenv("BATCH_SIZE"), 50)
    # How many keywords the producer enqueues per fill cycle
    PRODUCER_BATCH_SIZE: int = _int(os.getenv("PRODUCER_BATCH_SIZE"), 100)
    # Bounded queues keep memory predictable on 100k–500k+ jobs
    JOB_QUEUE_MAXSIZE: int = _int(os.getenv("JOB_QUEUE_MAXSIZE"), 200)
    RESULT_QUEUE_MAXSIZE: int = _int(os.getenv("RESULT_QUEUE_MAXSIZE"), 200)
    # Excel writer flushes this many rows before considering a save
    EXCEL_WRITE_BATCH_SIZE: int = _int(os.getenv("EXCEL_WRITE_BATCH_SIZE"), 10)
    # Persist workbook at most this often (seconds) when dirty
    EXCEL_SAVE_INTERVAL_SECONDS: float = _float(
        os.getenv("EXCEL_SAVE_INTERVAL_SECONDS"), 5.0
    )
    CHECKPOINT_INTERVAL: int = _int(os.getenv("CHECKPOINT_INTERVAL"), 25)
    # Slim checkpoints omit per-keyword task dumps (required for 100k+ rows)
    CHECKPOINT_SLIM: bool = _bool(os.getenv("CHECKPOINT_SLIM"), True)
    # Pages in the shared browser (Playwright sync uses 1; reserved for future async)
    BROWSER_PAGE_POOL_SIZE: int = _int(os.getenv("BROWSER_PAGE_POOL_SIZE"), 1)
    MAX_RETRIES: int = _int(os.getenv("MAX_RETRIES"), 0)
    RETRY_DELAY_SECONDS: float = _float(os.getenv("RETRY_DELAY_SECONDS"), 0.5)
    # Minimal pacing — one keyword at a time; avoid artificial multi-second sleeps
    REQUEST_DELAY_SECONDS: float = _float(os.getenv("REQUEST_DELAY_SECONDS"), 0.25)
    DELAY_JITTER_RATIO: float = _float(os.getenv("DELAY_JITTER_RATIO"), 0.2)
    CAPTCHA_BACKOFF_SECONDS: float = _float(os.getenv("CAPTCHA_BACKOFF_SECONDS"), 10.0)
    # Soft batch pause (0 = disabled for maximum throughput)
    BATCH_KEYWORDS_MIN: int = _int(os.getenv("BATCH_KEYWORDS_MIN"), 40)
    BATCH_KEYWORDS_MAX: int = _int(os.getenv("BATCH_KEYWORDS_MAX"), 50)
    BATCH_COOLDOWN_MIN_SECONDS: float = _float(
        os.getenv("BATCH_COOLDOWN_MIN_SECONDS"), 0.0
    )
    BATCH_COOLDOWN_MAX_SECONDS: float = _float(
        os.getenv("BATCH_COOLDOWN_MAX_SECONDS"), 0.0
    )
    BATCH_RECYCLE_BROWSER: bool = _bool(os.getenv("BATCH_RECYCLE_BROWSER"), False)
    BATCH_RECYCLE_EVERY_N: int = _int(os.getenv("BATCH_RECYCLE_EVERY_N"), 0)
    FINAL_RETRY_PASS: bool = _bool(os.getenv("FINAL_RETRY_PASS"), True)
    HUMAN_LIKE_SEARCH: bool = _bool(os.getenv("HUMAN_LIKE_SEARCH"), False)
    HUMAN_LIKE_EVERY_N: int = _int(os.getenv("HUMAN_LIKE_EVERY_N"), 20)
    # Require extracted business names for Local Pack "Yes" (accuracy)
    REQUIRE_PACK_NAMES: bool = _bool(os.getenv("REQUIRE_PACK_NAMES"), True)
    # Appended to locality cells so "Sydney" → "Sydney Family Lawyer"
    KEYWORD_SUFFIX: str = os.getenv("KEYWORD_SUFFIX", "Family Lawyer")
    # Google uule location string for Local Pack geo bias (Sydney AU)
    GOOGLE_UULE_LOCATION: str = os.getenv(
        "GOOGLE_UULE_LOCATION", "Sydney,New South Wales,Australia"
    )

    # Data provider — default Playwright (no API keys required)
    # playwright | auto | serpapi | places
    SCRAPE_PROVIDER: str = os.getenv("SCRAPE_PROVIDER", "playwright")
    SERPAPI_KEY: str = os.getenv("SERPAPI_KEY", "")
    SERPAPI_LOCATION: str = os.getenv(
        "SERPAPI_LOCATION", "Sydney, New South Wales, Australia"
    )
    GOOGLE_PLACES_API_KEY: str = os.getenv("GOOGLE_PLACES_API_KEY", "")

    # Playwright — only used when SCRAPE_PROVIDER=playwright (or auto with no API keys)
    PLAYWRIGHT_HEADLESS: bool = _bool(os.getenv("PLAYWRIGHT_HEADLESS"), True)
    PLAYWRIGHT_TIMEOUT_MS: int = _int(os.getenv("PLAYWRIGHT_TIMEOUT_MS"), 35000)
    PLAYWRIGHT_NAVIGATION_TIMEOUT_MS: int = _int(
        os.getenv("PLAYWRIGHT_NAVIGATION_TIMEOUT_MS"), 50000
    )
    PLAYWRIGHT_SLOW_MO_MS: int = _int(os.getenv("PLAYWRIGHT_SLOW_MO_MS"), 0)
    GOOGLE_SEARCH_URL: str = os.getenv(
        "GOOGLE_SEARCH_URL", "https://www.google.com.au/search"
    )
    GOOGLE_LOCALE: str = os.getenv("GOOGLE_LOCALE", "en-AU")
    GOOGLE_GL: str = os.getenv("GOOGLE_GL", "au")
    GOOGLE_HL: str = os.getenv("GOOGLE_HL", "en")
    # Stanmore NSW (Fletch Law office area) — biases Local Pack geography
    GEO_LATITUDE: float = _float(os.getenv("GEO_LATITUDE"), -33.8945)
    GEO_LONGITUDE: float = _float(os.getenv("GEO_LONGITUDE"), 151.1636)
    GEO_ACCURACY: float = _float(os.getenv("GEO_ACCURACY"), 100.0)
    TIMEZONE_ID: str = os.getenv("TIMEZONE_ID", "Australia/Sydney")
    USER_AGENT: str = os.getenv(
        "USER_AGENT",
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
    )

    # Excel — auto-detect candidates for legal / geo keyword sheets
    DEFAULT_KEYWORD_COLUMN_CANDIDATES: tuple[str, ...] = (
        "keyword",
        "keywords",
        "query",
        "queries",
        "search term",
        "search_term",
        "search terms",
        "search query",
        "term",
        "terms",
        "locality",
        "suburb",
        "place",
        "location",
        "area",
        "town",
        "city",
        "postcode",
        "postal code",
        "zip",
        "zipcode",
    )
    RESULT_COLUMNS: dict[str, str] = {
        "local_pack_found": "Local Pack Found",
        "business_count": "Business Count",
        "business_names": "Business Names",
        "status": "Status",
        "error": "Error",
        "processed_time": "Processed Time",
    }

    # Logging
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")
    LOG_MAX_BYTES: int = _int(os.getenv("LOG_MAX_BYTES"), 10 * 1024 * 1024)
    LOG_BACKUP_COUNT: int = _int(os.getenv("LOG_BACKUP_COUNT"), 5)
    IN_MEMORY_LOG_LIMIT: int = _int(os.getenv("IN_MEMORY_LOG_LIMIT"), 500)

    # Progress polling
    PROGRESS_POLL_INTERVAL_MS: int = _int(os.getenv("PROGRESS_POLL_INTERVAL_MS"), 1000)

    @classmethod
    def ensure_directories(cls) -> None:
        """Create required filesystem directories if they do not exist."""
        for folder in (
            cls.UPLOAD_FOLDER,
            cls.OUTPUT_FOLDER,
            cls.LOG_FOLDER,
            cls.CHECKPOINT_FOLDER,
        ):
            folder.mkdir(parents=True, exist_ok=True)


Config.ensure_directories()
