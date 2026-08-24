"""One Playwright browser per worker thread — supports 5–6 parallel visible browsers."""

from __future__ import annotations

import threading
from typing import Any

from config import Config
from services.logging_service import get_logger
from services.parser_service import ParserService
from services.playwright_service import PlaywrightService, SearchResult
from services.search_provider import PlaywrightProvider

logger = get_logger("browser")


class ThreadLocalBrowserPool:
    """
    Each pipeline worker thread owns its own Playwright browser.

    Playwright's sync API is greenlet-bound: ``start()`` and ``search`` must run
    on the same OS thread. This pool lazily creates one browser per thread so
    5 worker threads ⇒ 5 visible Chrome windows for manual CAPTCHA solving.
    """

    def __init__(self) -> None:
        self._tls = threading.local()
        self._lock = threading.RLock()
        self._active_workers: set[int] = set()

    @property
    def provider(self) -> PlaywrightProvider | None:
        return getattr(self._tls, "provider", None)

    def bind_worker(self, worker_id: int) -> None:
        """Call at the start of each pipeline worker thread."""
        self._tls.worker_id = worker_id

    def start(self) -> None:
        """Browsers start lazily on each worker's first search."""
        logger.info(
            "Thread-local browser pool ready (target_workers=%s, headless=%s).",
            Config.WORKER_COUNT,
            Config.PLAYWRIGHT_HEADLESS,
        )

    def stop(self, *, keep_alive: bool = False) -> None:
        if keep_alive:
            logger.info("Thread-local pool keep-alive (paused).")
            return
        provider = getattr(self._tls, "provider", None)
        if provider is not None:
            try:
                provider.stop()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Thread-local browser stop: %s", exc)
            self._tls.provider = None

    def ensure_ready(self) -> None:
        self._ensure_provider()

    def recycle(self, *, clear_storage: bool = False) -> None:
        provider = getattr(self._tls, "provider", None)
        if provider is None:
            return
        logger.info(
            "Recycling browser for worker %s (clear_storage=%s).",
            getattr(self._tls, "worker_id", "?"),
            clear_storage,
        )
        if clear_storage and hasattr(provider, "reset_blocked_session"):
            provider.reset_blocked_session()
            return
        provider.stop()
        self._tls.provider = None
        self._ensure_provider()

    def search(self, keyword: str, *, locality: str | None = None) -> SearchResult:
        provider = self._ensure_provider()
        with self._lock:
            result = provider.search_with_retries(keyword, locality=locality)
        return result

    def stats(self) -> dict[str, Any]:
        return {
            "mode": "thread_local",
            "active_workers": len(self._active_workers),
            "worker_id": getattr(self._tls, "worker_id", None),
        }

    def _ensure_provider(self) -> PlaywrightProvider:
        existing = getattr(self._tls, "provider", None)
        if existing is not None:
            existing.ensure_ready()
            return existing

        worker_id = int(getattr(self._tls, "worker_id", 0))
        logger.info("Launching Playwright browser for worker %s …", worker_id)
        playwright = PlaywrightService(parser=ParserService(), worker_id=worker_id)
        playwright.start()
        provider = PlaywrightProvider(playwright)
        self._tls.provider = provider
        with self._lock:
            self._active_workers.add(worker_id)
        logger.info("Worker %s browser ready.", worker_id)
        return provider
