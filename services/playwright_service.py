"""Playwright browser lifecycle — fast, accurate, single shared Chrome session."""

from __future__ import annotations

import base64
import random
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from config import Config
from services.logging_service import get_logger
from services.parser_service import LocalPackParseResult, ParserService
from services.stealth import STEALTH_INIT_SCRIPT, delay_with_jitter, human_pause

logger = get_logger("browser")

CAPTCHA_ERROR_PREFIX = "GOOGLE_CAPTCHA"
BROWSER_CLOSED_MARKER = "has been closed"


def build_uule(location: str) -> str:
    """
    Encode a Google ``uule`` location parameter.

    Canonical form used by SERP tools: w+CAIQICI + base64(length_byte + location).
    Improves Local Pack geo accuracy vs IP-only / geolocation alone.
    """
    loc = (location or "").strip()
    if not loc:
        return ""
    raw = bytes([len(loc)]) + loc.encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return "w+CAIQICI" + encoded


class PlaywrightServiceError(Exception):
    """Raised for navigation / browser failures."""


@dataclass
class SearchResult:
    """Outcome of searching a single keyword."""

    keyword: str
    parse_result: LocalPackParseResult | None
    error: str | None = None
    attempts: int = 1
    captcha: bool = False


class PlaywrightService:
    """
    One Chrome + one page for the whole job.

    Speed + accuracy (2026 research):
    - Reuse one browser/page (never relaunch per keyword)
    - Direct SERP URL with gl/hl/uule for AU Local Pack bias
    - Cheap CAPTCHA checks (no full HTML dump on happy path)
    - Pack-scoped parsing via ParserService
    """

    def __init__(self, parser: ParserService | None = None) -> None:
        self._parser = parser or ParserService()
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._lock = threading.RLock()
        self._started = False
        self._searches_done = 0
        self._captcha_streak = 0
        self._profile_dir = Config.BASE_DIR / ".browser_profile"
        self._storage_state_path = self._profile_dir / "storage_state.json"
        self._uule = build_uule(Config.GOOGLE_UULE_LOCATION)

    @property
    def is_started(self) -> bool:
        return self._started

    def start(self) -> None:
        with self._lock:
            if self._started and self._is_page_alive():
                return
            self._shutdown_unlocked()
            try:
                from playwright.sync_api import sync_playwright

                self._playwright = sync_playwright().start()
                self._profile_dir.mkdir(parents=True, exist_ok=True)

                launch_args = [
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-infobars",
                    "--headless=new",
                ]
                launch_kwargs: dict[str, Any] = {
                    "headless": Config.PLAYWRIGHT_HEADLESS,
                    "slow_mo": Config.PLAYWRIGHT_SLOW_MO_MS,
                    "args": launch_args,
                    "ignore_default_args": ["--enable-automation"],
                }
                try:
                    self._browser = self._playwright.chromium.launch(
                        channel="chrome", **launch_kwargs
                    )
                    logger.info("Chrome ready (single shared instance).")
                except Exception as chrome_exc:  # noqa: BLE001
                    logger.warning("Chrome unavailable (%s); using Chromium.", chrome_exc)
                    self._browser = self._playwright.chromium.launch(**launch_kwargs)

                context_kwargs: dict[str, Any] = {
                    "user_agent": Config.USER_AGENT,
                    "locale": Config.GOOGLE_LOCALE,
                    "timezone_id": Config.TIMEZONE_ID,
                    "geolocation": {
                        "latitude": Config.GEO_LATITUDE,
                        "longitude": Config.GEO_LONGITUDE,
                        "accuracy": Config.GEO_ACCURACY,
                    },
                    "permissions": ["geolocation"],
                    "viewport": {"width": 1366, "height": 900},
                    "java_script_enabled": True,
                    "color_scheme": "light",
                    "extra_http_headers": {"Accept-Language": "en-AU,en;q=0.9"},
                }
                if self._storage_state_path.exists():
                    context_kwargs["storage_state"] = str(self._storage_state_path)
                    logger.info("Restored saved browser cookies.")

                self._context = self._browser.new_context(**context_kwargs)
                self._context.set_default_timeout(Config.PLAYWRIGHT_TIMEOUT_MS)
                self._context.set_default_navigation_timeout(
                    Config.PLAYWRIGHT_NAVIGATION_TIMEOUT_MS
                )
                self._context.add_init_script(STEALTH_INIT_SCRIPT)
                self._context.route("**/*", self._route_handler)

                self._page = self._context.new_page()
                self._started = True
                self._searches_done = 0
                self._captcha_streak = 0
                self._warmup()
                self._persist_storage()
                logger.info(
                    "Browser session ready (gl=%s, uule=%s).",
                    Config.GOOGLE_GL,
                    "yes" if self._uule else "no",
                )
            except Exception as exc:  # noqa: BLE001
                logger.error("Failed to start Playwright: %s", exc)
                self._shutdown_unlocked()
                raise PlaywrightServiceError(f"Failed to start Playwright: {exc}") from exc

    def stop(self) -> None:
        with self._lock:
            self._persist_storage()
            self._shutdown_unlocked()

    def ensure_ready(self) -> None:
        with self._lock:
            if self._started and self._is_page_alive():
                return
            logger.warning("Browser unhealthy — restarting.")
            self._shutdown_unlocked()
        self.start()

    def create_context(self) -> Any:
        self.ensure_ready()
        return self._context

    def release_context(self, context: Any = None) -> None:
        return

    def search_keyword(self, keyword: str, context: Any | None = None) -> SearchResult:
        del context
        with self._lock:
            try:
                self.ensure_ready()
                assert self._page is not None
                page = self._page

                if self._searches_done > 0:
                    base = Config.REQUEST_DELAY_SECONDS
                    if self._captcha_streak > 0:
                        base = max(base, min(8.0, Config.CAPTCHA_BACKOFF_SECONDS * 0.5))
                    delay_with_jitter(base, Config.DELAY_JITTER_RATIO)

                logger.info("Searching: %s", keyword)
                every_n = max(1, Config.HUMAN_LIKE_EVERY_N)
                if Config.HUMAN_LIKE_SEARCH and self._searches_done % every_n == 0:
                    self._human_search(page, keyword)
                else:
                    self._direct_search(page, keyword)

                blocked = self._detect_block(page)
                if blocked:
                    self._captcha_streak += 1
                    logger.error(
                        "Google block for '%s' (streak=%s)",
                        keyword,
                        self._captcha_streak,
                    )
                    return SearchResult(
                        keyword=keyword, parse_result=None, error=blocked, captcha=True
                    )

                self._captcha_streak = 0
                # Brief settle for late Local Pack hydration (keep short for throughput)
                page.wait_for_timeout(random.randint(80, 160))
                try:
                    page.wait_for_selector(
                        "div.VkpGBb, div.rllt__details, div[data-local-attribute], #lu_map, #rso",
                        timeout=1200,
                    )
                except Exception:  # noqa: BLE001
                    pass
                parse_result = self._parser.parse_from_page(page)
                self._searches_done += 1
                if self._searches_done % 20 == 0:
                    self._persist_storage()
                return SearchResult(
                    keyword=keyword, parse_result=parse_result, error=None
                )
            except Exception as exc:  # noqa: BLE001
                message = self._friendly_error(exc)
                logger.error("Search failed for '%s': %s", keyword, message)
                if BROWSER_CLOSED_MARKER in message.lower() or "TargetClosed" in message:
                    self._mark_dead()
                return SearchResult(keyword=keyword, parse_result=None, error=message)

    def search_with_retries(self, keyword: str, context: Any | None = None) -> SearchResult:
        last: SearchResult | None = None
        attempts = max(1, Config.MAX_RETRIES + 1)
        for attempt in range(1, attempts + 1):
            result = self.search_keyword(keyword, context=context)
            result.attempts = attempt
            if result.error is None and result.parse_result is not None:
                return result
            last = result
            if result.captcha:
                if attempt < attempts:
                    time.sleep(min(4.0, Config.CAPTCHA_BACKOFF_SECONDS * 0.25))
                    continue
                break
            if attempt < attempts:
                if result.error and BROWSER_CLOSED_MARKER in result.error.lower():
                    try:
                        self.ensure_ready()
                    except Exception as exc:  # noqa: BLE001
                        logger.error("Browser recovery failed: %s", exc)
                get_logger("retry").warning(
                    "Retry %s/%s for '%s': %s",
                    attempt,
                    Config.MAX_RETRIES,
                    keyword,
                    result.error,
                )
                delay_with_jitter(Config.RETRY_DELAY_SECONDS * attempt, 0.25)
        assert last is not None
        return last

    def _route_handler(self, route: Any) -> None:
        """Block fonts/media; keep images (map tiles help Local Pack detection)."""
        try:
            resource_type = route.request.resource_type
            if resource_type in {"media", "font"}:
                route.abort()
            else:
                route.continue_()
        except Exception:  # noqa: BLE001
            try:
                route.continue_()
            except Exception:  # noqa: BLE001
                pass

    def _direct_search(self, page: Any, keyword: str) -> None:
        page.goto(self._build_search_url(keyword), wait_until="domcontentloaded")
        try:
            page.wait_for_selector(
                "#search, #rso, div.VkpGBb, #lu_map, #center_col, div.rllt__details",
                timeout=4500,
            )
        except Exception:  # noqa: BLE001
            pass
        self._dismiss_consent(page)

    def _human_search(self, page: Any, keyword: str) -> None:
        try:
            if "google." not in (page.url or "").lower() or "/search" in (page.url or ""):
                page.goto("https://www.google.com.au/", wait_until="domcontentloaded")
                human_pause(0.15, 0.35)
                self._dismiss_consent(page)
            selector = None
            for cand in ("textarea[name='q']", "input[name='q']"):
                loc = page.locator(cand).first
                if loc.count() > 0 and loc.is_visible(timeout=500):
                    selector = cand
                    break
            if not selector:
                self._direct_search(page, keyword)
                return
            loc = page.locator(selector).first
            loc.click(timeout=2500)
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
            loc.type(keyword, delay=random.randint(18, 40))
            page.keyboard.press("Enter")
            try:
                page.wait_for_selector(
                    "#search, #rso, div.VkpGBb, #lu_map, a[data-cid]", timeout=6000
                )
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001
            logger.debug("Human search fallback: %s", exc)
            self._direct_search(page, keyword)

    def _dismiss_consent(self, page: Any) -> None:
        for selector in (
            "button#L2AGLb",
            "button:has-text('Accept all')",
            "button:has-text('I agree')",
        ):
            try:
                loc = page.locator(selector).first
                if loc.count() > 0 and loc.is_visible(timeout=200):
                    loc.click(timeout=1000)
                    return
            except Exception:  # noqa: BLE001
                continue

    def _warmup(self) -> None:
        assert self._page is not None
        try:
            self._page.goto("https://www.google.com.au/", wait_until="domcontentloaded")
            self._dismiss_consent(self._page)
            human_pause(0.2, 0.4)
            logger.info("Warmup complete.")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Warmup skipped: %s", exc)

    def _persist_storage(self) -> None:
        if self._context is None:
            return
        try:
            self._profile_dir.mkdir(parents=True, exist_ok=True)
            self._context.storage_state(path=str(self._storage_state_path))
        except Exception:  # noqa: BLE001
            pass

    def _is_page_alive(self) -> bool:
        if not self._page or not self._context or not self._browser:
            return False
        try:
            _ = self._page.url
            return True
        except Exception:  # noqa: BLE001
            return False

    def _mark_dead(self) -> None:
        self._started = False
        self._page = None

    def _shutdown_unlocked(self) -> None:
        for closer in (self._page, self._context, self._browser):
            try:
                if closer is not None:
                    closer.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            if self._playwright is not None:
                self._playwright.stop()
        except Exception:  # noqa: BLE001
            pass
        self._page = self._context = self._browser = self._playwright = None
        self._started = False

    def _detect_block(self, page: Any) -> str | None:
        """Fast CAPTCHA detection without dumping full page HTML each keyword."""
        try:
            url = (page.url or "").lower()
            title = (page.title() or "").lower()
        except Exception as exc:  # noqa: BLE001
            if BROWSER_CLOSED_MARKER in str(exc).lower():
                self._mark_dead()
            return f"Unable to read SERP page: {exc}"

        if "/sorry/" in url or "google.com/sorry" in url:
            return (
                f"{CAPTCHA_ERROR_PREFIX}: Google CAPTCHA / unusual traffic. "
                "Keyword will be retried later."
            )

        try:
            blocked = page.evaluate(
                """() => {
                  if (document.querySelector('#captcha-form, form#captcha-form')) return true;
                  if (document.querySelector('iframe[src*="recaptcha"]')) return true;
                  const t = (document.body && document.body.innerText || '').slice(0, 1200).toLowerCase();
                  return t.includes('unusual traffic')
                      || t.includes('our systems have detected')
                      || t.includes('detected unusual traffic from your computer');
                }"""
            )
            if blocked:
                return (
                    f"{CAPTCHA_ERROR_PREFIX}: Google CAPTCHA / unusual traffic. "
                    "Keyword will be retried later."
                )
        except Exception:  # noqa: BLE001
            pass

        if "before you continue" in title:
            return (
                f"{CAPTCHA_ERROR_PREFIX}: Consent/CAPTCHA interstitial. "
                "Keyword will be retried later."
            )
        return None

    def _build_search_url(self, keyword: str) -> str:
        params = {
            "q": keyword,
            "hl": Config.GOOGLE_HL,
            "gl": Config.GOOGLE_GL,
            "pws": "0",
            "num": "10",
        }
        if self._uule:
            params["uule"] = self._uule
        return f"{Config.GOOGLE_SEARCH_URL}?{urlencode(params)}"

    def _friendly_error(self, exc: Exception) -> str:
        name = type(exc).__name__
        text = str(exc)
        if "Timeout" in name or "timeout" in text.lower():
            return f"Navigation timeout: {text}"
        if "net::" in text or "Network" in name:
            return f"Network failure: {text}"
        return f"{name}: {text}"
