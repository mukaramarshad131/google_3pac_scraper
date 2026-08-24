"""Selenium browser provider — JS rendering + BeautifulSoup parsing fallback."""

from __future__ import annotations

import threading
import time
from typing import Any
from urllib.parse import urlencode

from config import Config
from services.logging_service import get_logger
from services.parser_service import ParserService
from services.http_stealth import CAPTCHA_ERROR_PREFIX, detect_google_block
from services.playwright_service import SearchResult
from utils.location_resolver import SearchLocation, resolve_search_location

logger = get_logger("browser")


def build_google_search_url(keyword: str, location: SearchLocation) -> str:
    params = {
        "q": keyword,
        "hl": Config.GOOGLE_HL,
        "gl": Config.GOOGLE_GL,
        "pws": "0",
        "num": "10",
        "tbs": "li:1",
    }
    if location.uule:
        params["uule"] = location.uule
    return f"{Config.GOOGLE_SEARCH_URL}?{urlencode(params)}"


def detect_captcha_in_html(html: str, *, url: str = "") -> str | None:
    """Backward-compatible alias — delegates to ``detect_google_block``."""
    return detect_google_block(html, url=url)


class SeleniumGoogleProvider:
    """Reusable Selenium Chrome session with per-keyword location bias."""

    def __init__(self) -> None:
        self._parser = ParserService()
        self._driver: Any = None
        self._lock = threading.RLock()
        self._started = False

    def start(self) -> None:
        with self._lock:
            if self._started and self._driver is not None:
                return
            try:
                from selenium import webdriver
                from selenium.webdriver.chrome.options import Options
            except ImportError as exc:
                raise RuntimeError(
                    "Selenium is not installed. Run: pip install selenium"
                ) from exc

            options = Options()
            if Config.PLAYWRIGHT_HEADLESS:
                options.add_argument("--headless=new")
            options.add_argument(f"--user-agent={Config.USER_AGENT}")
            options.add_argument("--disable-dev-shm-usage")
            options.add_argument("--disable-blink-features=AutomationControlled")
            options.add_argument("--lang=en-AU")
            options.add_experimental_option("excludeSwitches", ["enable-automation"])
            options.add_experimental_option("useAutomationExtension", False)
            self._driver = webdriver.Chrome(options=options)
            self._driver.set_page_load_timeout(
                max(30, Config.PLAYWRIGHT_NAVIGATION_TIMEOUT_MS // 1000)
            )
            self._started = True
            logger.info("Selenium Google provider ready.")

    def stop(self) -> None:
        with self._lock:
            if self._driver is not None:
                try:
                    self._driver.quit()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Selenium quit failed: %s", exc)
            self._driver = None
            self._started = False

    def ensure_ready(self) -> None:
        if not self._started or self._driver is None:
            self.start()

    def search_with_retries(
        self,
        keyword: str,
        context: object | None = None,
        *,
        locality: str | None = None,
    ) -> SearchResult:
        del context
        last: SearchResult | None = None
        attempts = max(1, Config.MAX_RETRIES + 1)
        for attempt in range(1, attempts + 1):
            result = self._search_once(keyword, locality=locality)
            result.attempts = attempt
            if result.error is None and result.parse_result is not None:
                return result
            last = result
            if attempt < attempts:
                time.sleep(Config.RETRY_DELAY_SECONDS * attempt)
        assert last is not None
        return last

    def _search_once(
        self, keyword: str, *, locality: str | None = None
    ) -> SearchResult:
        if Config.REQUEST_DELAY_SECONDS > 0:
            time.sleep(min(0.35, Config.REQUEST_DELAY_SECONDS * 0.15))
        location = resolve_search_location(keyword, locality=locality)
        url = build_google_search_url(keyword, location)
        with self._lock:
            self.ensure_ready()
            assert self._driver is not None
            try:
                self._driver.get(url)
                html = str(self._driver.page_source)
            except Exception as exc:  # noqa: BLE001
                logger.error("Selenium search failed for '%s': %s", keyword, exc)
                return SearchResult(keyword=keyword, parse_result=None, error=str(exc))

        blocked = detect_captcha_in_html(html, url=url)
        if blocked:
            return SearchResult(
                keyword=keyword, parse_result=None, error=blocked, captcha=True
            )

        parse_result = self._parser.parse_html(html)
        parse_result.details["search_location"] = location.uule_location
        parse_result.details["location_source"] = location.source
        parse_result.details["provider"] = "selenium"
        logger.info(
            "Selenium '%s' @ %s: local_pack=%s count=%s",
            keyword,
            location.locality,
            parse_result.found_label,
            parse_result.business_count,
        )
        return SearchResult(keyword=keyword, parse_result=parse_result, error=None)
