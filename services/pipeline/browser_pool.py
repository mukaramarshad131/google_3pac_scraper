"""Single-browser pool — launch once, reuse page/context for the whole job."""

from __future__ import annotations

import threading
from typing import Any

from config import Config
from services.logging_service import get_logger
from services.playwright_service import PlaywrightService, SearchResult
from services.search_provider import SearchProvider

logger = get_logger("browser")


class BrowserPool:
    """
    Owns one Playwright browser (or SearchProvider) for the job lifetime.

    CRITICAL: Playwright's sync API is greenlet-bound to the OS thread that
    called ``start()``. All ``search`` / ``recycle`` / ``stop`` calls must
    happen on that same thread. The orchestrator enforces this by running the
    Playwright worker inline on the job pipeline thread.
    """

    def __init__(self, provider: SearchProvider) -> None:
        self._provider = provider
        self._lock = threading.RLock()
        self._started = False
        self._searches = 0

    @property
    def provider(self) -> SearchProvider:
        return self._provider

    def start(self) -> None:
        with self._lock:
            self._provider.start()
            self._started = True
            self._searches = 0
            logger.info(
                "Browser pool ready (page_pool=%s, provider=%s).",
                Config.BROWSER_PAGE_POOL_SIZE,
                type(self._provider).__name__,
            )

    def stop(self, *, keep_alive: bool = False) -> None:
        """Stop the provider unless keep_alive (pause should preserve cookies)."""
        with self._lock:
            if keep_alive:
                logger.info("Browser pool keep-alive (paused).")
                return
            try:
                self._provider.stop()
            finally:
                self._started = False

    def ensure_ready(self) -> None:
        with self._lock:
            self._provider.ensure_ready()
            self._started = True

    def recycle(self, *, clear_storage: bool = False) -> None:
        """Stop + start the provider, optionally clearing blocked browser state."""
        with self._lock:
            logger.info("Recycling browser pool session.")
            if clear_storage and hasattr(self._provider, "reset_blocked_session"):
                self._provider.reset_blocked_session()
                self._started = True
                self._searches = 0
                return
            try:
                self._provider.stop()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Recycle stop: %s", exc)
            self._provider.start()
            self._started = True
            self._searches = 0

    def search(self, keyword: str, *, locality: str | None = None) -> SearchResult:
        """Thread-safe search through the shared provider/browser."""
        with self._lock:
            self._provider.ensure_ready()
            result = self._provider.search_with_retries(keyword, locality=locality)
            self._searches += 1
            return result

    def stats(self) -> dict[str, Any]:
        return {"started": self._started, "searches": self._searches}
