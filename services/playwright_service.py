"""Playwright browser lifecycle — fast, accurate, single shared Chrome session."""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from config import Config
from services.captcha_solver import CaptchaSolver, FreeCaptchaSolver
from services.logging_service import get_logger
from services.parser_service import LocalPackParseResult, ParserService
from services.stealth import (
    STEALTH_INIT_SCRIPT,
    delay_with_jitter,
    human_mouse_nudge,
    human_pause,
    human_scroll,
    human_type,
    random_viewport,
)
from utils.location_resolver import (
    SearchLocation,
    geolocation_for_location,
    resolve_search_location,
)

logger = get_logger("browser")

CAPTCHA_ERROR_PREFIX = "GOOGLE_CAPTCHA"
BROWSER_CLOSED_MARKER = "has been closed"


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

    def __init__(self, parser: ParserService | None = None, worker_id: int = 0) -> None:
        self._parser = parser or ParserService()
        self._worker_id = worker_id
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._lock = threading.RLock()
        self._started = False
        self._searches_done = 0
        self._captcha_streak = 0
        self._profile_dir = Config.BASE_DIR / ".browser_profile" / f"worker_{worker_id}"
        self._storage_state_path = self._profile_dir / "storage_state.json"
        self._current_location: SearchLocation | None = None
        self._captcha_solver = CaptchaSolver()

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
                ]
                if Config.PLAYWRIGHT_HEADLESS:
                    launch_args.append("--headless=new")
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
                    "geolocation": geolocation_for_location(
                        resolve_search_location("Sydney", locality="Sydney")
                    ),
                    "permissions": ["geolocation"],
                    "viewport": random_viewport(),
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
                    "Browser session ready (worker=%s, gl=%s, location_mode=%s).",
                    self._worker_id,
                    Config.GOOGLE_GL,
                    Config.LOCATION_MODE,
                )
            except Exception as exc:  # noqa: BLE001
                logger.error("Failed to start Playwright: %s", exc)
                self._shutdown_unlocked()
                raise PlaywrightServiceError(f"Failed to start Playwright: {exc}") from exc

    def stop(self) -> None:
        with self._lock:
            self._persist_storage()
            self._shutdown_unlocked()

    def reset_blocked_session(self) -> None:
        """Restart without keeping storage from a Google block/interstitial."""
        with self._lock:
            self._shutdown_unlocked()
            try:
                self._storage_state_path.unlink(missing_ok=True)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not remove blocked storage state: %s", exc)
        self.start()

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

    def search_keyword(
        self,
        keyword: str,
        context: Any | None = None,
        *,
        locality: str | None = None,
    ) -> SearchResult:
        del context
        with self._lock:
            try:
                self.ensure_ready()
                assert self._page is not None
                page = self._page
                location = resolve_search_location(keyword, locality=locality)
                self._current_location = location

                if self._context is not None:
                    try:
                        geo = geolocation_for_location(location)
                        self._context.set_geolocation(geo)
                        page.set_viewport_size(random_viewport())
                        logger.info(
                            "Location for '%s': %s (%s) geo=%s",
                            keyword,
                            location.locality,
                            location.source,
                            geo,
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Failed to update geolocation: %s", exc)

                if self._searches_done > 0:
                    base = Config.REQUEST_DELAY_SECONDS
                    if self._captcha_streak > 0:
                        base = max(base, min(8.0, Config.CAPTCHA_BACKOFF_SECONDS * 0.5))
                    delay_with_jitter(base, Config.DELAY_JITTER_RATIO)

                logger.info("Searching keyword: %s", keyword)
                every_n = max(1, Config.HUMAN_LIKE_EVERY_N)
                if Config.HUMAN_LIKE_SEARCH and self._searches_done % every_n == 0:
                    self._human_search(page, keyword, location)
                else:
                    self._direct_search(page, keyword, location)

                blocked = self._detect_block(page)
                if blocked:
                    if Config.CAPTCHA_AUTO_SOLVE:
                        if self._auto_solve_captcha(page):
                            logger.info(
                                "Worker %s: CAPTCHA auto-solved for '%s'.",
                                self._worker_id,
                                keyword,
                            )
                            blocked = None
                    if blocked and Config.CAPTCHA_MANUAL_WAIT and not Config.PLAYWRIGHT_HEADLESS:
                        logger.warning(
                            "Worker %s: CAPTCHA detected for '%s' — solve it in the "
                            "browser window (waiting up to %ss).",
                            self._worker_id,
                            keyword,
                            Config.CAPTCHA_MANUAL_WAIT_SECONDS,
                        )
                        if self._wait_for_captcha_clear(page):
                            logger.info(
                                "Worker %s: CAPTCHA cleared for '%s' — continuing.",
                                self._worker_id,
                                keyword,
                            )
                            blocked = None
                    if blocked:
                        self._captcha_streak += 1
                        logger.error(
                            "Google block for '%s' (worker=%s, streak=%s)",
                            keyword,
                            self._worker_id,
                            self._captcha_streak,
                        )
                        return SearchResult(
                            keyword=keyword,
                            parse_result=None,
                            error=blocked,
                            captcha=True,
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
                if parse_result.details is not None:
                    parse_result.details["search_location"] = location.uule_location
                    parse_result.details["location_source"] = location.source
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

    def search_with_retries(
        self,
        keyword: str,
        context: Any | None = None,
        *,
        locality: str | None = None,
    ) -> SearchResult:
        last: SearchResult | None = None
        attempts = max(1, Config.MAX_RETRIES + 1)
        for attempt in range(1, attempts + 1):
            result = self.search_keyword(keyword, context=context, locality=locality)
            result.attempts = attempt
            if result.error is None and result.parse_result is not None:
                return result
            last = result
            if result.captcha:
                if Config.CAPTCHA_MANUAL_WAIT and not Config.PLAYWRIGHT_HEADLESS:
                    if attempt < attempts:
                        delay_with_jitter(Config.RETRY_DELAY_SECONDS, 0.25)
                        continue
                logger.warning(
                    "CAPTCHA for '%s' (worker=%s) — no more retries in this browser.",
                    keyword,
                    self._worker_id,
                )
                return result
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

    def _direct_search(
        self, page: Any, keyword: str, location: SearchLocation
    ) -> None:
        page.goto(
            self._build_search_url(keyword, location),
            wait_until="domcontentloaded",
        )
        try:
            page.wait_for_selector(
                "#search, #rso, div.VkpGBb, #lu_map, #center_col, div.rllt__details",
                timeout=4500,
            )
        except Exception:  # noqa: BLE001
            pass
        self._dismiss_consent(page)

    def _human_search(
        self, page: Any, keyword: str, location: SearchLocation
    ) -> None:
        try:
            if "google." not in (page.url or "").lower() or "/search" in (page.url or ""):
                page.goto("https://www.google.com.au/", wait_until="domcontentloaded")
                human_pause(0.25, 0.45)
                self._dismiss_consent(page)
            selector = None
            for cand in ("textarea[name='q']", "input[name='q']"):
                loc = page.locator(cand).first
                if loc.count() > 0 and loc.is_visible(timeout=500):
                    selector = cand
                    break
            if selector:
                human_mouse_nudge(page)
                human_type(page, selector, keyword)
                page.keyboard.press("Enter")
                human_pause(0.35, 0.75)
                try:
                    page.wait_for_selector(
                        "#search, #rso, div.VkpGBb, #lu_map, a[data-cid]", timeout=9000
                    )
                except Exception:  # noqa: BLE001
                    pass
                human_scroll(page)
                # Re-apply geo bias — human typing alone does not set uule.
                page.goto(
                    self._build_search_url(keyword, location),
                    wait_until="domcontentloaded",
                )
                try:
                    page.wait_for_selector(
                        "#search, #rso, div.VkpGBb, #lu_map, a[data-cid]", timeout=9000
                    )
                except Exception:  # noqa: BLE001
                    pass
                return
            self._direct_search(page, keyword, location)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Human search fallback: %s", exc)
            self._direct_search(page, keyword, location)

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

    def _wait_for_captcha_clear(self, page: Any) -> bool:
        """Poll until the user solves CAPTCHA in the visible browser window."""
        deadline = time.monotonic() + max(10.0, float(Config.CAPTCHA_MANUAL_WAIT_SECONDS))
        while time.monotonic() < deadline:
            if not self._detect_block(page):
                return True
            try:
                page.wait_for_timeout(2000)
            except Exception:  # noqa: BLE001
                time.sleep(2)
        return False

    def _auto_solve_captcha(self, page: Any) -> bool:
        """Free browser-only CAPTCHA handling — no API keys."""
        solver = FreeCaptchaSolver(worker_id=self._worker_id)
        if not solver.enabled:
            return False
        return solver.solve(page, is_blocked=lambda: bool(self._detect_block(page)))

    def _build_search_url(self, keyword: str, location: SearchLocation) -> str:
        params = {
            "q": keyword,
            "hl": Config.GOOGLE_HL,
            "gl": Config.GOOGLE_GL,
            "pws": "0",
            "num": "10",
            "tbs": "li:1",  # local search bias
        }
        uule = location.uule
        if uule:
            params["uule"] = uule
        return f"{Config.GOOGLE_SEARCH_URL}?{urlencode(params)}"

    def _friendly_error(self, exc: Exception) -> str:
        name = type(exc).__name__
        text = str(exc)
        if "Timeout" in name or "timeout" in text.lower():
            return f"Navigation timeout: {text}"
        if "net::" in text or "Network" in name:
            return f"Network failure: {text}"
        return f"{name}: {text}"
