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
    HOST: str = os.getenv("HOST", "127.0.0.1")
    PORT: int = _int(os.getenv("PORT"), 5000)
    OPEN_BROWSER: bool = _bool(os.getenv("OPEN_BROWSER"), True)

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
    # Playwright: each worker thread owns its own browser (see ThreadLocalBrowserPool).
    WORKER_COUNT: int = _int(os.getenv("WORKER_COUNT"), 5)
    BATCH_SIZE: int = _int(os.getenv("BATCH_SIZE"), 50)
    # How many keywords the producer enqueues per fill cycle
    PRODUCER_BATCH_SIZE: int = _int(os.getenv("PRODUCER_BATCH_SIZE"), 100)
    # Bounded queues keep memory predictable on 100k–500k+ jobs
    JOB_QUEUE_MAXSIZE: int = _int(os.getenv("JOB_QUEUE_MAXSIZE"), 200)
    RESULT_QUEUE_MAXSIZE: int = _int(os.getenv("RESULT_QUEUE_MAXSIZE"), 200)
    # Excel writer flushes this many rows before considering a save
    EXCEL_WRITE_BATCH_SIZE: int = _int(os.getenv("EXCEL_WRITE_BATCH_SIZE"), 1)
    # Persist workbook at most this often (seconds) when dirty
    EXCEL_SAVE_INTERVAL_SECONDS: float = _float(
        os.getenv("EXCEL_SAVE_INTERVAL_SECONDS"), 5.0
    )
    CHECKPOINT_INTERVAL: int = _int(os.getenv("CHECKPOINT_INTERVAL"), 25)
    # Slim checkpoints omit per-keyword task dumps (required for 100k+ rows)
    CHECKPOINT_SLIM: bool = _bool(os.getenv("CHECKPOINT_SLIM"), True)
    # Pages in the shared browser (Playwright sync uses 1; reserved for future async)
    BROWSER_PAGE_POOL_SIZE: int = _int(os.getenv("BROWSER_PAGE_POOL_SIZE"), 1)
    MAX_RETRIES: int = _int(os.getenv("MAX_RETRIES"), 2)
    RETRY_DELAY_SECONDS: float = _float(os.getenv("RETRY_DELAY_SECONDS"), 10.0)
    # Conservative browser pacing. Use API providers for high volume.
    REQUEST_DELAY_SECONDS: float = _float(os.getenv("REQUEST_DELAY_SECONDS"), 8.0)
    DELAY_JITTER_RATIO: float = _float(os.getenv("DELAY_JITTER_RATIO"), 0.65)
    CAPTCHA_BACKOFF_SECONDS: float = _float(os.getenv("CAPTCHA_BACKOFF_SECONDS"), 60.0)
    CAPTCHA_BACKOFF_MULTIPLIER_MAX: int = _int(
        os.getenv("CAPTCHA_BACKOFF_MULTIPLIER_MAX"), 4
    )
    CAPTCHA_STOP_AFTER_STREAK: int = _int(os.getenv("CAPTCHA_STOP_AFTER_STREAK"), 50)
    # 100% free automatic CAPTCHA handling (browser automation — no API keys).
    CAPTCHA_AUTO_SOLVE: bool = _bool(os.getenv("CAPTCHA_AUTO_SOLVE"), True)
    CAPTCHA_SOLVER: str = os.getenv("CAPTCHA_SOLVER", "free")
    CAPTCHA_SOLVE_TIMEOUT_SECONDS: float = _float(
        os.getenv("CAPTCHA_SOLVE_TIMEOUT_SECONDS"), 40.0
    )
    CAPTCHA_SOLVE_POLL_SECONDS: float = _float(
        os.getenv("CAPTCHA_SOLVE_POLL_SECONDS"), 2.0
    )
    # Optional manual fallback if automation cannot clear the block.
    CAPTCHA_MANUAL_WAIT: bool = _bool(os.getenv("CAPTCHA_MANUAL_WAIT"), False)
    CAPTCHA_MANUAL_WAIT_SECONDS: float = _float(
        os.getenv("CAPTCHA_MANUAL_WAIT_SECONDS"), 40.0
    )
    # Automated cooldowns after successful keyword processing.
    COOLDOWN_SHORT_AFTER: int = _int(os.getenv("COOLDOWN_SHORT_AFTER"), 20)
    COOLDOWN_SHORT_SECONDS: float = _float(os.getenv("COOLDOWN_SHORT_SECONDS"), 10.0)
    COOLDOWN_LONG_AFTER: int = _int(os.getenv("COOLDOWN_LONG_AFTER"), 100)
    COOLDOWN_LONG_SECONDS_MIN: float = _float(
        os.getenv("COOLDOWN_LONG_SECONDS_MIN"), 120.0
    )
    COOLDOWN_LONG_SECONDS_MAX: float = _float(
        os.getenv("COOLDOWN_LONG_SECONDS_MAX"), 180.0
    )
    # Legacy alias — midpoint of long cooldown range
    COOLDOWN_LONG_SECONDS: float = _float(
        os.getenv("COOLDOWN_LONG_SECONDS"),
        (120.0 + 180.0) / 2,
    )
    # Legacy batch cooldown options (randomized pause after each batch).
    BATCH_KEYWORDS_MIN: int = _int(os.getenv("BATCH_KEYWORDS_MIN"), 8)
    BATCH_KEYWORDS_MAX: int = _int(os.getenv("BATCH_KEYWORDS_MAX"), 12)
    BATCH_COOLDOWN_MIN_SECONDS: float = _float(
        os.getenv("BATCH_COOLDOWN_MIN_SECONDS"), 300.0
    )
    BATCH_COOLDOWN_MAX_SECONDS: float = _float(
        os.getenv("BATCH_COOLDOWN_MAX_SECONDS"), 900.0
    )
    BATCH_RECYCLE_BROWSER: bool = _bool(os.getenv("BATCH_RECYCLE_BROWSER"), True)
    BATCH_RECYCLE_EVERY_N: int = _int(os.getenv("BATCH_RECYCLE_EVERY_N"), 2)
    FINAL_RETRY_PASS: bool = _bool(os.getenv("FINAL_RETRY_PASS"), True)
    HUMAN_LIKE_SEARCH: bool = _bool(os.getenv("HUMAN_LIKE_SEARCH"), True)
    HUMAN_LIKE_EVERY_N: int = _int(os.getenv("HUMAN_LIKE_EVERY_N"), 1)
    # Require extracted business names for Local Pack "Yes" (accuracy)
    REQUIRE_PACK_NAMES: bool = _bool(os.getenv("REQUIRE_PACK_NAMES"), True)
    # Appended to locality cells so "Sydney" → "Sydney Family Lawyer"
    KEYWORD_SUFFIX: str = os.getenv("KEYWORD_SUFFIX", "Family Lawyer")
    # keyword = derive uule from suburb in keyword | pool = rotate env list | hybrid
    LOCATION_MODE: str = os.getenv("LOCATION_MODE", "keyword")
    # Fallback chain when Playwright fails: selenium,http (comma-separated)
    BROWSER_FALLBACK_ORDER: str = os.getenv("BROWSER_FALLBACK_ORDER", "http")
    # Google uule location string for Local Pack geo bias (Sydney AU)
    GOOGLE_UULE_LOCATION: str = os.getenv(
        "GOOGLE_UULE_LOCATION", "Sydney,New South Wales,Australia"
    )
    GOOGLE_UULE_LOCATIONS: tuple[str, ...] = tuple(
        item.strip()
        for item in os.getenv("GOOGLE_UULE_LOCATIONS", "").split("|")
        if item.strip()
    )

    # Data provider — 100% free browser scraping only (no paid/trial APIs).
    FREE_ONLY_MODE: bool = _bool(os.getenv("FREE_ONLY_MODE"), True)
    # playwright | auto | serpapi | places | serper
    SCRAPE_PROVIDER: str = os.getenv("SCRAPE_PROVIDER", "playwright")
    SERPAPI_KEY: str = os.getenv("SERPAPI_KEY", "")
    SERPAPI_LOCATION: str = os.getenv(
        "SERPAPI_LOCATION", "Sydney, New South Wales, Australia"
    )
    GOOGLE_PLACES_API_KEY: str = os.getenv("GOOGLE_PLACES_API_KEY", "")
    # Serper.dev — 2,500 free queries on signup (no card), no CAPTCHA
    SERPER_API_KEY: str = os.getenv("SERPER_API_KEY", "")

    # Playwright — visible browsers for manual CAPTCHA solving
    PLAYWRIGHT_HEADLESS: bool = _bool(os.getenv("PLAYWRIGHT_HEADLESS"), False)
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
    GEO_RANDOM_JITTER_METERS: float = _float(
        os.getenv("GEO_RANDOM_JITTER_METERS"), 2500.0
    )
    TIMEZONE_ID: str = os.getenv("TIMEZONE_ID", "Australia/Sydney")
    USER_AGENT: str = os.getenv(
        "USER_AGENT",
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
    )

    # Stealth HTTP (curl_cffi) — TLS fingerprint + session for CAPTCHA avoidance
    HTTP_IMPERSONATE: str = os.getenv("HTTP_IMPERSONATE", "chrome131")
    HTTP_WARMUP_GOOGLE: bool = _bool(os.getenv("HTTP_WARMUP_GOOGLE"), True)
    HTTP_DEFAULT_TIMEOUT: float = _float(os.getenv("HTTP_DEFAULT_TIMEOUT"), 30.0)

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
