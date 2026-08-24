"""Browser rendering engines for JS-required pages.

This module is a compliant browser fallback for pages that need JavaScript
execution. It intentionally does not spoof browser fingerprints, hide
automation, solve CAPTCHAs, or rotate identities. Instead it focuses on the
parts that improve reliability without bypass behavior: persistent cookies,
bounded timeouts, ordinary browser configuration, and clean lifecycle handling.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Literal

from config import Config
from services.logging_service import get_logger

logger = get_logger("browser")

BrowserEngineName = Literal["playwright", "selenium"]

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


class BrowserEngineError(RuntimeError):
    """Raised when a browser engine cannot launch or load a page."""


class BrowserEngine(ABC):
    """Small shared interface for browser-backed page loading.

    Higher-level scraping code can depend on this interface and choose an
    engine at runtime. Keeping the surface area tiny makes it easy to add
    future compliant engines without changing parser code.
    """

    @abstractmethod
    def goto(self, url: str, *, wait_until: str = "networkidle") -> str:
        """Navigate to a URL and return the rendered page HTML."""

    @abstractmethod
    def close(self) -> None:
        """Release browser resources."""

    def __enter__(self) -> "BrowserEngine":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()


class PlaywrightBrowserEngine(BrowserEngine):
    """Playwright implementation for normal JavaScript rendering.

    A persistent browser context is used so cookies and site preferences can
    carry across requests within the same scraping job. This avoids repeatedly
    creating cold sessions, helps consent pages stay accepted, and makes long
    jobs easier to resume. It does not alter JavaScript-visible browser
    fingerprints or attempt to bypass anti-bot challenges.
    """

    def __init__(
        self,
        *,
        headless: bool = False,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout_ms: int = 60_000,
        navigation_timeout_ms: int = 90_000,
        profile_dir: str | Path | None = None,
        viewport: dict[str, int] | None = None,
        locale: str = "en-AU",
        timezone_id: str = "Australia/Sydney",
        channel: str | None = "chrome",
    ) -> None:
        self.headless = headless
        self.user_agent = user_agent
        self.timeout_ms = timeout_ms
        self.navigation_timeout_ms = navigation_timeout_ms
        self.profile_dir = Path(profile_dir or (Config.BASE_DIR / ".browser_engine"))
        self.viewport = viewport or {"width": 1366, "height": 900}
        self.locale = locale
        self.timezone_id = timezone_id
        self.channel = channel

        self._playwright: Any = None
        self._context: Any = None
        self._page: Any = None

    def start(self) -> None:
        """Launch Playwright lazily on first use."""
        if self._context is not None and self._page is not None:
            return
        try:
            from playwright.sync_api import sync_playwright

            self.profile_dir.mkdir(parents=True, exist_ok=True)
            self._playwright = sync_playwright().start()
            launch_kwargs: dict[str, Any] = {
                "headless": self.headless,
                "user_agent": self.user_agent,
                "viewport": self.viewport,
                "locale": self.locale,
                "timezone_id": self.timezone_id,
                "args": ["--disable-dev-shm-usage"],
            }
            if self.channel:
                launch_kwargs["channel"] = self.channel

            try:
                self._context = self._playwright.chromium.launch_persistent_context(
                    str(self.profile_dir),
                    **launch_kwargs,
                )
            except Exception as chrome_exc:  # noqa: BLE001
                if not self.channel:
                    raise
                logger.warning(
                    "Chrome channel unavailable (%s); using bundled Chromium.",
                    chrome_exc,
                )
                launch_kwargs.pop("channel", None)
                self._context = self._playwright.chromium.launch_persistent_context(
                    str(self.profile_dir),
                    **launch_kwargs,
                )

            self._context.set_default_timeout(self.timeout_ms)
            self._context.set_default_navigation_timeout(self.navigation_timeout_ms)
            self._page = self._context.pages[0] if self._context.pages else None
            if self._page is None:
                self._page = self._context.new_page()
            logger.info("Playwright browser engine ready.")
        except Exception as exc:  # noqa: BLE001
            self.close()
            raise BrowserEngineError(f"Failed to launch Playwright: {exc}") from exc

    def goto(self, url: str, *, wait_until: str = "networkidle") -> str:
        """Navigate to a page, wait for rendering, and return HTML."""
        self.start()
        assert self._page is not None
        try:
            self._page.goto(url, wait_until=wait_until)
            return str(self._page.content())
        except Exception as exc:  # noqa: BLE001
            raise BrowserEngineError(f"Playwright navigation failed: {exc}") from exc

    def diagnostics(self) -> dict[str, Any]:
        """Return ordinary browser diagnostics for debugging configuration."""
        self.start()
        assert self._page is not None
        try:
            return dict(
                self._page.evaluate(
                    """() => ({
                        userAgent: navigator.userAgent,
                        language: navigator.language,
                        languages: navigator.languages,
                        cookieEnabled: navigator.cookieEnabled,
                        platform: navigator.platform
                    })"""
                )
            )
        except Exception as exc:  # noqa: BLE001
            raise BrowserEngineError(f"Browser diagnostics failed: {exc}") from exc

    def close(self) -> None:
        """Close the browser context and Playwright runtime."""
        try:
            if self._context is not None:
                self._context.close()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Playwright context close failed: %s", exc)
        try:
            if self._playwright is not None:
                self._playwright.stop()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Playwright runtime stop failed: %s", exc)
        self._page = None
        self._context = None
        self._playwright = None


class SeleniumBrowserEngine(BrowserEngine):
    """Optional Selenium implementation for teams already using WebDriver.

    Selenium is imported lazily so the project still runs when it is not
    installed. This wrapper is intentionally plain WebDriver automation for
    normal rendering and debugging workflows.
    """

    def __init__(
        self,
        *,
        headless: bool = False,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout_seconds: int = 90,
    ) -> None:
        self.headless = headless
        self.user_agent = user_agent
        self.timeout_seconds = timeout_seconds
        self._driver: Any = None

    def start(self) -> None:
        """Launch Selenium lazily on first use."""
        if self._driver is not None:
            return
        try:
            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options

            options = Options()
            if self.headless:
                options.add_argument("--headless=new")
            options.add_argument(f"--user-agent={self.user_agent}")
            options.add_argument("--disable-dev-shm-usage")
            self._driver = webdriver.Chrome(options=options)
            self._driver.set_page_load_timeout(self.timeout_seconds)
            logger.info("Selenium browser engine ready.")
        except ImportError as exc:
            raise BrowserEngineError(
                "Selenium is not installed. Install selenium to use this engine."
            ) from exc
        except Exception as exc:  # noqa: BLE001
            self.close()
            raise BrowserEngineError(f"Failed to launch Selenium: {exc}") from exc

    def goto(self, url: str, *, wait_until: str = "networkidle") -> str:
        """Navigate to a page and return HTML.

        Selenium does not expose Playwright-style wait_until modes directly;
        the argument is accepted for interface compatibility.
        """
        del wait_until
        self.start()
        assert self._driver is not None
        try:
            self._driver.get(url)
            return str(self._driver.page_source)
        except Exception as exc:  # noqa: BLE001
            raise BrowserEngineError(f"Selenium navigation failed: {exc}") from exc

    def close(self) -> None:
        """Quit the Selenium driver if it is running."""
        try:
            if self._driver is not None:
                self._driver.quit()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Selenium driver quit failed: %s", exc)
        self._driver = None


def get_browser_engine(
    engine: BrowserEngineName = "playwright",
    **kwargs: Any,
) -> BrowserEngine:
    """Create a browser engine by name.

    The factory keeps calling code independent from a specific automation
    library. Unknown engines fail early with a clear message.
    """
    if engine == "playwright":
        return PlaywrightBrowserEngine(**kwargs)
    if engine == "selenium":
        return SeleniumBrowserEngine(**kwargs)
    raise ValueError(f"Unsupported browser engine: {engine}")
