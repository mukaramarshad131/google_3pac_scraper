"""Stealth HTTP client — Chrome TLS fingerprint, headers, and session continuity.

Why this module exists
----------------------
Anti-bot systems (including Google's CAPTCHA) score requests on three signals:

1. **TLS fingerprint (JA3/JA4)** — Python's default urllib3/requests stack presents a
   fingerprint that differs from real Chrome. ``curl_cffi`` closes this gap via
   ``impersonate=``, making the TLS handshake match a real browser.

2. **Header consistency** — A Chrome User-Agent paired with wrong ``sec-ch-ua`` or
   mismatched ``sec-fetch-*`` values is an instant bot flag. Every header here
   references the same Chrome major version.

3. **Session continuity** — Cold sessions with zero cookies look like scripts.
   A persistent ``Session`` accumulates cookies across requests within a job,
   mimicking a user who has visited the site before.

CAPTCHA handling
----------------
This module **detects** Google block pages and returns structured results instead
of raising unhandled exceptions. Callers mark keywords for retry rather than
crashing the pipeline.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Literal, Optional

from curl_cffi import requests
from curl_cffi.requests import Response, Session
from curl_cffi.requests.exceptions import RequestException, Timeout

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Chrome 131 fingerprint constants — keep version strings in sync everywhere.
# ---------------------------------------------------------------------------

CHROME_MAJOR = "131"
CHROME_VERSION = f"{CHROME_MAJOR}.0.0.0"

CHROME_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    f"Chrome/{CHROME_VERSION} Safari/537.36"
)

ImpersonateTarget = Literal[
    "chrome",
    "chrome131",
    "chrome120",
    "firefox",
    "safari",
    "edge",
]

ALLOWED_IMPERSONATIONS: frozenset[str] = frozenset(
    {"chrome", "chrome131", "chrome120", "firefox", "safari", "edge"}
)

# Maps friendly aliases to curl_cffi impersonate targets.
_IMPERSONATE_ALIASES: dict[str, str] = {
    "chrome": "chrome131",
}

CAPTCHA_ERROR_PREFIX = "GOOGLE_CAPTCHA"
GOOGLE_HOME_URL = "https://www.google.com.au/"

CHROME_HEADERS: dict[str, str] = {
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"
    ),
    "Accept-Language": "en-AU,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br, zstd",
    "User-Agent": CHROME_USER_AGENT,
    "sec-ch-ua": (
        f'"Google Chrome";v="{CHROME_MAJOR}", '
        f'"Chromium";v="{CHROME_MAJOR}", '
        '"Not_A Brand";v="24"'
    ),
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "sec-fetch-dest": "document",
    "sec-fetch-mode": "navigate",
    "sec-fetch-site": "none",
    "sec-fetch-user": "?1",
    "upgrade-insecure-requests": "1",
    "priority": "u=0, i",
}


# ---------------------------------------------------------------------------
# Exceptions — distinguish network failures from CAPTCHA blocks.
# ---------------------------------------------------------------------------


class StealthHttpError(RuntimeError):
    """Base error for stealth HTTP failures."""


class StealthTimeoutError(StealthHttpError):
    """Request exceeded the configured timeout."""


class StealthConnectionError(StealthHttpError):
    """Network or TLS connection failure."""


class StealthCaptchaError(StealthHttpError):
    """Google returned a CAPTCHA / unusual-traffic page (not a crash)."""

    def __init__(self, message: str, *, url: str = "", html: str = "") -> None:
        super().__init__(message)
        self.url = url
        self.html = html


# ---------------------------------------------------------------------------
# Response wrapper — CAPTCHA is a result, not an unhandled exception.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StealthResponse:
    """Structured HTTP result so callers never mis-parse a CAPTCHA page."""

    url: str
    status_code: int
    text: str
    blocked: bool
    block_reason: str | None = None

    @property
    def ok(self) -> bool:
        return not self.blocked and 200 <= self.status_code < 400


def build_chrome_headers(
    *,
    accept_language: str = "en-AU,en;q=0.9",
    user_agent: str | None = None,
) -> dict[str, str]:
    """Return a fresh Chrome header set with internally consistent version strings."""
    headers = dict(CHROME_HEADERS)
    headers["Accept-Language"] = accept_language
    if user_agent:
        headers["User-Agent"] = user_agent
    return headers


def navigation_headers(
    *,
    referer: str | None = None,
    same_origin: bool = False,
) -> dict[str, str]:
    """Build sec-fetch-* headers appropriate for the navigation type."""
    if referer and same_origin:
        return {
            "Referer": referer,
            "sec-fetch-site": "same-origin",
            "sec-fetch-mode": "navigate",
            "sec-fetch-dest": "document",
            "sec-fetch-user": "?1",
        }
    if referer:
        return {
            "Referer": referer,
            "sec-fetch-site": "cross-site",
            "sec-fetch-mode": "navigate",
            "sec-fetch-dest": "document",
            "sec-fetch-user": "?1",
        }
    return {
        "sec-fetch-site": "none",
        "sec-fetch-mode": "navigate",
        "sec-fetch-dest": "document",
        "sec-fetch-user": "?1",
    }


def detect_google_block(html: str, *, url: str = "") -> str | None:
    """
    Detect Google CAPTCHA / sorry-page content.

    Returns a human-readable reason string, or ``None`` if the page looks clean.
    """
    lowered_url = (url or "").lower()
    if "/sorry/" in lowered_url or "google.com/sorry" in lowered_url:
        return (
            f"{CAPTCHA_ERROR_PREFIX}: Google CAPTCHA / unusual traffic. "
            "Keyword will be retried later."
        )

    snippet = (html or "")[:8000].lower()
    captcha_markers = (
        "unusual traffic",
        "our systems have detected",
        "detected unusual traffic from your computer",
        "before you continue to google",
        "captcha-form",
        "id=\"captcha-form\"",
        "recaptcha",
        "/sorry/index",
    )
    if any(marker in snippet for marker in captcha_markers):
        if "recaptcha" in snippet or "captcha" in snippet or "/sorry/" in snippet:
            return (
                f"{CAPTCHA_ERROR_PREFIX}: Google CAPTCHA / unusual traffic. "
                "Keyword will be retried later."
            )
    return None


def resolve_impersonate(target: str) -> str:
    """Normalize impersonation target to a curl_cffi-supported value."""
    normalized = (target or "chrome131").strip().lower()
    if normalized not in ALLOWED_IMPERSONATIONS:
        allowed = ", ".join(sorted(ALLOWED_IMPERSONATIONS))
        raise ValueError(f"impersonate must be one of: {allowed}")
    return _IMPERSONATE_ALIASES.get(normalized, normalized)


class StealthSession:
    """
    Persistent curl_cffi session that mimics real Chrome browser traffic.

    Create **one instance per scraping job** (or per target domain) and reuse it
    for every request so cookies accumulate naturally.

    Parameters
    ----------
    impersonate:
        curl_cffi TLS target (``chrome131`` recommended — matches CHROME_HEADERS).
    headers:
        Extra headers merged onto the default Chrome set.
    timeout:
        Default socket timeout in seconds for each request.
    accept_language:
        Override Accept-Language (default ``en-AU`` for Google AU scraping).
    """

    def __init__(
        self,
        impersonate: str = "chrome131",
        headers: Optional[dict[str, str]] = None,
        timeout: float = 30.0,
        accept_language: str = "en-AU,en;q=0.9",
    ) -> None:
        self.impersonate = resolve_impersonate(impersonate)
        self.timeout = timeout
        self.headers = build_chrome_headers(accept_language=accept_language)
        if headers:
            self.headers.update(headers)
        self.session: Session = requests.Session()
        self.session.headers.update(self.headers)
        self._google_warmed = False
        self._request_count = 0

    def _request(self, method: str, url: str, **kwargs: Any) -> Response:
        """Send a request with consistent TLS impersonation and headers."""
        timeout = kwargs.pop("timeout", self.timeout)
        request_headers = {**self.headers, **kwargs.pop("headers", {})}

        try:
            response = self.session.request(
                method,
                url,
                headers=request_headers,
                impersonate=self.impersonate,
                timeout=timeout,
                allow_redirects=True,
                **kwargs,
            )
            self._request_count += 1
            return response
        except Timeout as exc:
            logger.warning("Timeout while requesting %s: %s", url, exc)
            raise StealthTimeoutError(f"Request timed out: {url}") from exc
        except RequestException as exc:
            logger.warning("HTTP request failed for %s: %s", url, exc)
            raise StealthConnectionError(f"HTTP request failed: {url}") from exc

    def get(self, url: str, **kwargs: Any) -> Response:
        """GET with Chrome TLS fingerprint and persistent cookies."""
        response = self._request("GET", url, **kwargs)
        if response.status_code >= 400:
            logger.warning("HTTP %s for %s", response.status_code, url)
        return response

    def post(self, url: str, **kwargs: Any) -> Response:
        """POST with Chrome TLS fingerprint and persistent cookies."""
        response = self._request("POST", url, **kwargs)
        if response.status_code >= 400:
            logger.warning("HTTP %s for %s", response.status_code, url)
        return response

    def fetch(
        self,
        url: str,
        *,
        referer: str | None = None,
        same_origin: bool = False,
        timeout: float | None = None,
        raise_on_block: bool = False,
    ) -> StealthResponse:
        """
        Fetch a URL and return a structured result.

        CAPTCHA pages are detected and returned with ``blocked=True`` instead of
        being treated as successful HTML (which caused false "No pack" results).
        Set ``raise_on_block=True`` only when you explicitly want an exception.
        """
        extra = navigation_headers(referer=referer, same_origin=same_origin)
        kwargs: dict[str, Any] = {"headers": extra}
        if timeout is not None:
            kwargs["timeout"] = timeout

        response = self.get(url, **kwargs)
        final_url = str(response.url or url)
        text = response.text or ""
        block_reason = detect_google_block(text, url=final_url)
        blocked = block_reason is not None

        result = StealthResponse(
            url=final_url,
            status_code=response.status_code,
            text=text,
            blocked=blocked,
            block_reason=block_reason,
        )
        if blocked and raise_on_block:
            raise StealthCaptchaError(
                block_reason or "Google CAPTCHA detected",
                url=final_url,
                html=text,
            )
        return result

    def warmup_google(self, *, force: bool = False) -> None:
        """
        Visit Google homepage to seed cookies before SERP requests.

        Cold sessions with no cookie history are a common CAPTCHA trigger.
        Safe to call once at job start; skipped on subsequent calls unless
        ``force=True`` (e.g. after a CAPTCHA block).
        """
        if self._google_warmed and not force:
            return
        try:
            self.fetch(
                GOOGLE_HOME_URL,
                referer=None,
                same_origin=False,
                timeout=self.timeout,
            )
            self._google_warmed = True
            logger.info(
                "Google session warmed (%s cookies).",
                len(self.session.cookies),
            )
        except StealthHttpError as exc:
            logger.warning("Google warmup failed (non-fatal): %s", exc)

    def fetch_google_search(
        self,
        search_url: str,
        *,
        timeout: float | None = None,
    ) -> StealthResponse:
        """
        Fetch a Google SERP URL with proper Referer and same-origin sec-fetch.

        Automatically warms the session on first use.
        """
        self.warmup_google()
        return self.fetch(
            search_url,
            referer=GOOGLE_HOME_URL,
            same_origin=True,
            timeout=timeout,
            raise_on_block=False,
        )

    def reset(self) -> None:
        """Clear cookies and warmup state (use after CAPTCHA blocks)."""
        self.session.cookies.clear()
        self._google_warmed = False
        self._request_count = 0
        logger.info("Stealth session reset (cookies cleared).")

    @property
    def cookies(self) -> Any:
        """Active cookie jar for the current scraping session."""
        return self.session.cookies

    @property
    def request_count(self) -> int:
        return self._request_count


def get_default_session() -> StealthSession:
    """Lazy singleton — avoids creating sessions at import time."""
    global _DEFAULT_SESSION  # noqa: PLW0603
    if _DEFAULT_SESSION is None:
        try:
            from config import Config

            impersonate = getattr(Config, "HTTP_IMPERSONATE", "chrome131")
            timeout = float(getattr(Config, "HTTP_DEFAULT_TIMEOUT", 30.0))
        except Exception:  # noqa: BLE001
            impersonate = "chrome131"
            timeout = 30.0
        _DEFAULT_SESSION = StealthSession(
            impersonate=impersonate,
            timeout=timeout,
        )
    return _DEFAULT_SESSION


_DEFAULT_SESSION: StealthSession | None = None


def http_get_json(
    url: str,
    timeout: float = 40.0,
    session: StealthSession | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Fetch JSON via stealth session (API providers — SerpAPI, Places, etc.)."""
    caller = session or get_default_session()
    try:
        response = caller.get(url, timeout=timeout, **kwargs)
        response.raise_for_status()
        return json.loads(response.text)
    except Timeout as exc:
        raise StealthTimeoutError(f"JSON request timed out: {url}") from exc
    except RequestException as exc:
        raise StealthConnectionError(f"JSON request failed: {url}") from exc
    except ValueError as exc:
        logger.warning("Invalid JSON from %s", url)
        raise StealthHttpError("Invalid JSON response") from exc


def http_get_text(
    url: str,
    timeout: float = 40.0,
    session: StealthSession | None = None,
    *,
    google_search: bool = False,
    **kwargs: Any,
) -> str:
    """
    Fetch HTML/text via stealth session.

    When ``google_search=True``, uses Referer + warmup and detects CAPTCHA
    without raising (returns HTML either way — check with ``detect_google_block``).
    """
    caller = session or get_default_session()
    if google_search:
        result = caller.fetch_google_search(url, timeout=timeout)
        if result.blocked:
            logger.warning("Google block detected for %s", url)
        return result.text

    try:
        response = caller.get(url, timeout=timeout, **kwargs)
        return response.text
    except StealthHttpError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise StealthConnectionError(f"Text request failed: {url}") from exc


def http_post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
    timeout: float = 40.0,
    session: StealthSession | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Send a JSON POST via stealth session."""
    caller = session or get_default_session()
    request_headers = {"Content-Type": "application/json"}
    if headers:
        request_headers.update(headers)
    try:
        response = caller.post(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=request_headers,
            timeout=timeout,
            **kwargs,
        )
        response.raise_for_status()
        return json.loads(response.text)
    except Timeout as exc:
        raise StealthTimeoutError(f"POST timed out: {url}") from exc
    except RequestException as exc:
        raise StealthConnectionError(f"POST failed: {url}") from exc
    except ValueError as exc:
        raise StealthHttpError("Invalid JSON response") from exc


def example_usage() -> None:
    """
    Verify TLS fingerprint matches real Chrome.

    Run:  python -m services.http_stealth

    Expected: JA3/JA4 fingerprint consistent with Chrome 131, status 200.
    """
    print("=== StealthSession TLS fingerprint test ===\n")
    session = StealthSession(impersonate="chrome131")
    response = session.get("https://tls.browserleaks.com/json")
    print("Status:", response.status_code)
    print(response.text)
    print("\n=== Google warmup + CAPTCHA-safe fetch ===\n")
    session.warmup_google()
    result = session.fetch_google_search(
        "https://www.google.com.au/search?q=test&gl=au&hl=en"
    )
    print("Search status:", result.status_code)
    print("Blocked (CAPTCHA):", result.blocked)
    if result.block_reason:
        print("Block reason:", result.block_reason)
    else:
        print("Page length:", len(result.text), "bytes")


if __name__ == "__main__":
    example_usage()
