"""Unified search providers for Local Pack data (API-first, no CAPTCHA)."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Protocol

from curl_cffi import requests as curl_requests

from services.http_stealth import (
    CAPTCHA_ERROR_PREFIX,
    StealthHttpError,
    StealthSession,
    detect_google_block,
    http_get_json,
    http_post_json,
)
from services.selenium_service import (
    SeleniumGoogleProvider,
    build_google_search_url,
    detect_captcha_in_html,
)

from config import Config
from services.logging_service import get_logger
from services.parser_service import LocalPackParseResult, ParserService
from services.playwright_service import (
    PlaywrightService,
    SearchResult,
)
from utils.location_resolver import resolve_search_location

logger = get_logger("processing")


class SearchProvider(Protocol):
    """Interface used by the queue for one-keyword Local Pack lookups."""

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def ensure_ready(self) -> None: ...

    def search_with_retries(
        self,
        keyword: str,
        context: object | None = None,
        *,
        locality: str | None = None,
    ) -> SearchResult: ...


@dataclass
class ProviderInfo:
    name: str
    ready: bool
    message: str


def get_provider_info() -> ProviderInfo:
    provider = (Config.SCRAPE_PROVIDER or "playwright").strip().lower()
    workers = Config.WORKER_COUNT
    captcha_note = (
        "free auto CAPTCHA"
        if Config.CAPTCHA_AUTO_SOLVE
        else "manual CAPTCHA"
    )
    batch_note = (
        f"{workers} parallel browser(s) · {captcha_note} · "
        f"10s pause every {Config.COOLDOWN_SHORT_AFTER} keywords · "
        f"2–3min pause every {Config.COOLDOWN_LONG_AFTER} keywords"
    )
    if Config.FREE_ONLY_MODE or provider == "playwright":
        return ProviderInfo(
            "playwright",
            True,
            f"100% free browser scraping · {batch_note}",
        )
    if provider == "serper":
        ok = bool(Config.SERPER_API_KEY)
        return ProviderInfo(
            "serper",
            ok,
            "Serper.dev ready" if ok else "SERPER_API_KEY missing — get free key at serper.dev",
        )
    if provider == "serpapi":
        ok = bool(Config.SERPAPI_KEY)
        return ProviderInfo(
            "serpapi",
            ok,
            "SerpAPI ready" if ok else "SERPAPI_KEY missing in .env",
        )
    if provider == "places":
        ok = bool(Config.GOOGLE_PLACES_API_KEY)
        return ProviderInfo(
            "places",
            ok,
            "Places API ready" if ok else "GOOGLE_PLACES_API_KEY missing in .env",
        )
    return ProviderInfo("playwright", True, f"Browser scraping · {batch_note}")


def build_search_provider(playwright: PlaywrightService | None = None) -> SearchProvider:
    """Factory — free Playwright-only by default (no paid APIs)."""
    info = get_provider_info()
    logger.info("Search provider selected: %s (%s)", info.name, info.message)
    if Config.FREE_ONLY_MODE:
        return PlaywrightProvider(playwright or PlaywrightService())
    if info.name == "serper":
        return SerperProvider()
    if info.name == "serpapi":
        return SerpApiProvider()
    if info.name == "places":
        return PlacesApiProvider()
    primary = PlaywrightProvider(playwright or PlaywrightService())
    fallbacks: list[SearchProvider] = []
    for name in Config.BROWSER_FALLBACK_ORDER.split(","):
        token = name.strip().lower()
        if token == "selenium":
            fallbacks.append(SeleniumGoogleProvider())
        elif token == "http":
            fallbacks.append(HttpGoogleProvider())
    if not fallbacks:
        fallbacks.append(HttpGoogleProvider())
    return ChainedFallbackProvider(primary=primary, fallbacks=fallbacks)


def _serper_post(endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
    """POST to Serper.dev (their servers scrape Google — you never see CAPTCHA)."""
    if not Config.SERPER_API_KEY:
        raise RuntimeError("SERPER_API_KEY is not set in .env")
    url = f"https://google.serper.dev/{endpoint.lstrip('/')}"
    headers = {
        "X-API-KEY": Config.SERPER_API_KEY,
        "Content-Type": "application/json",
    }
    try:
        response = curl_requests.post(
            url,
            headers=headers,
            data=json.dumps(payload).encode("utf-8"),
            impersonate=Config.HTTP_IMPERSONATE,
            timeout=45,
        )
        response.raise_for_status()
        return response.json()
    except Exception as exc:  # noqa: BLE001
        raise StealthHttpError(f"Serper request failed: {exc}") from exc


def _extract_local_names(data: dict[str, Any]) -> list[str]:
    """Pull business names from Serper/SerpAPI-style JSON blobs."""
    names: list[str] = []
    buckets = (
        data.get("localResults"),
        data.get("local_results"),
        data.get("places"),
        data.get("localPack"),
        data.get("local_pack"),
    )
    for bucket in buckets:
        if isinstance(bucket, dict):
            bucket = bucket.get("places") or bucket.get("results") or []
        if not isinstance(bucket, list):
            continue
        for item in bucket:
            if not isinstance(item, dict):
                continue
            title = (item.get("title") or item.get("name") or "").strip()
            if title and title.lower() not in {n.lower() for n in names}:
                names.append(title)
            if len(names) >= 10:
                break
        if names:
            break
    return names[:5]


class SerperProvider:
    """
    Serper.dev — fastest free CAPTCHA-free Google data.

    Free tier: 2,500 queries on signup (no credit card).
    Uses /search (Local Pack in SERP) with /places fallback.
    Docs: https://serper.dev
    """

    def start(self) -> None:
        if not Config.SERPER_API_KEY:
            raise RuntimeError(
                "SERPER_API_KEY missing. Sign up free at https://serper.dev "
                "(2,500 queries, no credit card)."
            )
        logger.info("Serper.dev provider ready.")

    def stop(self) -> None:
        return

    def ensure_ready(self) -> None:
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
        location = resolve_search_location(keyword, locality=locality)
        location_label = location.uule_location.replace(",", ", ")
        base_payload: dict[str, Any] = {
            "q": keyword,
            "gl": Config.GOOGLE_GL,
            "hl": Config.GOOGLE_HL,
            "location": location_label,
            "num": 10,
        }
        try:
            data = _serper_post("search", base_payload)
        except StealthHttpError as exc:
            logger.error("Serper search failed for '%s': %s", keyword, exc)
            return SearchResult(keyword=keyword, parse_result=None, error=str(exc))

        names = _extract_local_names(data)
        if not names:
            try:
                places_data = _serper_post("places", base_payload)
                names = _extract_local_names(places_data)
            except StealthHttpError as exc:
                logger.debug("Serper /places fallback failed: %s", exc)

        found = len(names) > 0
        parse = LocalPackParseResult(
            local_pack_found=found,
            business_count=len(names) if found else 0,
            business_names=names[:3],
            confidence="high",
            details={
                "provider": "serper",
                "search_location": location.uule_location,
                "raw_count": len(names),
            },
        )
        logger.info(
            "Serper '%s' @ %s: local_pack=%s count=%s names=%s",
            keyword,
            location.locality,
            parse.found_label,
            parse.business_count,
            names[:3],
        )
        return SearchResult(keyword=keyword, parse_result=parse, error=None)


class SerpApiProvider:
    """
    SerpAPI Google Search — returns real `local_results` (Local Pack) without CAPTCHA.

    Docs: https://serpapi.com/google-local-pack
    """

    def start(self) -> None:
        if not Config.SERPAPI_KEY:
            raise RuntimeError("SERPAPI_KEY is not set in .env")
        logger.info("SerpAPI provider ready.")

    def stop(self) -> None:
        return

    def ensure_ready(self) -> None:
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
            time.sleep(Config.REQUEST_DELAY_SECONDS * 0.15)  # light pacing for API
        location = resolve_search_location(keyword, locality=locality)
        params = {
            "engine": "google",
            "q": keyword,
            "gl": Config.GOOGLE_GL,
            "hl": Config.GOOGLE_HL,
            "google_domain": "google.com.au",
            "api_key": Config.SERPAPI_KEY,
            "num": "10",
        }
        serp_location = location.uule_location.replace(",", ", ")
        if serp_location:
            params["location"] = serp_location
        url = "https://serpapi.com/search.json?" + urllib.parse.urlencode(params)
        try:
            data = http_get_json(url, timeout=45)
        except Exception as exc:  # noqa: BLE001
            logger.error("SerpAPI request failed for '%s': %s", keyword, exc)
            return SearchResult(keyword=keyword, parse_result=None, error=str(exc))

        if data.get("error"):
            return SearchResult(
                keyword=keyword, parse_result=None, error=str(data["error"])
            )

        local_results = data.get("local_results") or data.get("local_pack") or []
        if isinstance(local_results, dict):
            local_results = local_results.get("places") or local_results.get("results") or []

        names: list[str] = []
        for item in local_results:
            if not isinstance(item, dict):
                continue
            title = (item.get("title") or item.get("name") or "").strip()
            if title and title.lower() not in {n.lower() for n in names}:
                names.append(title)
            if len(names) >= 10:
                break

        # Some responses put pack entries under place_results / knowledge graph only
        if not names:
            place = data.get("place_results") or {}
            title = (place.get("title") or "").strip()
            if title:
                names = [title]

        found = len(names) > 0
        parse = LocalPackParseResult(
            local_pack_found=found,
            business_count=len(names) if found else 0,
            business_names=names,
            confidence="high" if found else "high",
            details={"provider": "serpapi", "raw_count": len(local_results), "search_location": location.uule_location},
        )
        logger.info(
            "SerpAPI '%s': local_pack=%s count=%s names=%s",
            keyword,
            parse.found_label,
            parse.business_count,
            names,
        )
        return SearchResult(keyword=keyword, parse_result=parse, error=None)


class PlacesApiProvider:
    """
    Google Places API (New) Text Search — CAPTCHA-free local business results.

    Excellent proxy for Local Pack presence/competition for legal local SEO.
    """

    def start(self) -> None:
        if not Config.GOOGLE_PLACES_API_KEY:
            raise RuntimeError("GOOGLE_PLACES_API_KEY is not set in .env")
        logger.info("Google Places API provider ready.")

    def stop(self) -> None:
        return

    def ensure_ready(self) -> None:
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
            time.sleep(min(0.35, Config.REQUEST_DELAY_SECONDS * 0.2))
        location = resolve_search_location(keyword, locality=locality)
        body = {
            "textQuery": keyword,
            "languageCode": Config.GOOGLE_HL or "en",
            "regionCode": (Config.GOOGLE_GL or "au").upper(),
            "maxResultCount": 5,
            "locationBias": {
                "circle": {
                    "center": {
                        "latitude": location.latitude,
                        "longitude": location.longitude,
                    },
                    "radius": 50000.0,
                }
            },
        }
        url = "https://places.googleapis.com/v1/places:searchText"
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": Config.GOOGLE_PLACES_API_KEY,
            "X-Goog-FieldMask": "places.displayName,places.id,places.formattedAddress",
        }
        try:
            data = http_post_json(url, body, headers=headers, timeout=40)
        except Exception as exc:  # noqa: BLE001
            logger.error("Places API failed for '%s': %s", keyword, exc)
            return SearchResult(keyword=keyword, parse_result=None, error=str(exc))

        places = data.get("places") or []
        names: list[str] = []
        for place in places:
            display = place.get("displayName") or {}
            title = (display.get("text") or "").strip()
            if title and title.lower() not in {n.lower() for n in names}:
                names.append(title)
            if len(names) >= 10:
                break

        # Classic Local Pack shows up to 3 — keep up to 5 for richer competitive intel
        names = names[:5]
        found = len(names) > 0
        parse = LocalPackParseResult(
            local_pack_found=found,
            business_count=len(names) if found else 0,
            business_names=names,
            confidence="high",
            details={"provider": "places", "raw_count": len(places), "search_location": location.uule_location},
        )
        logger.info(
            "Places API '%s': local_pack=%s count=%s names=%s",
            keyword,
            parse.found_label,
            parse.business_count,
            names,
        )
        return SearchResult(keyword=keyword, parse_result=parse, error=None)


class ChainedFallbackProvider:
    """Primary provider with ordered fallbacks (Selenium, HTTP, etc.)."""

    def __init__(
        self,
        primary: SearchProvider,
        fallbacks: list[SearchProvider],
    ) -> None:
        self._primary = primary
        self._fallbacks = fallbacks

    def start(self) -> None:
        """Start primary only — fallbacks start lazily on first use."""
        self._primary.start()

    def _ensure_fallback(self, provider: SearchProvider) -> None:
        try:
            provider.ensure_ready()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                f"{type(provider).__name__} failed to start: {exc}"
            ) from exc

    def stop(self) -> None:
        self._primary.stop()
        for provider in self._fallbacks:
            try:
                provider.stop()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Fallback stop failed: %s", exc)

    def ensure_ready(self) -> None:
        self._primary.ensure_ready()

    def reset_blocked_session(self) -> None:
        if hasattr(self._primary, "reset_blocked_session"):
            self._primary.reset_blocked_session()

    def search_with_retries(
        self,
        keyword: str,
        context: object | None = None,
        *,
        locality: str | None = None,
    ) -> SearchResult:
        result = self._primary.search_with_retries(
            keyword, context=context, locality=locality
        )
        if not self._needs_fallback(result):
            return result

        for provider in self._fallbacks:
            provider_name = type(provider).__name__
            logger.warning(
                "Primary provider failed for '%s' (%s). Trying %s.",
                keyword,
                result.error or "no parse result",
                provider_name,
            )
            try:
                self._ensure_fallback(provider)
                fallback = provider.search_with_retries(
                    keyword, context=context, locality=locality
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("%s raised for '%s': %s", provider_name, keyword, exc)
                continue
            if fallback.error is None and fallback.parse_result is not None:
                logger.info("%s succeeded for '%s'.", provider_name, keyword)
                fallback.captcha = False
                return fallback
            logger.warning(
                "%s failed for '%s': %s",
                provider_name,
                keyword,
                fallback.error or "no parse result",
            )
        return result

    @staticmethod
    def _needs_fallback(result: SearchResult) -> bool:
        return bool(
            result.error
            or result.parse_result is None
            or (result.captcha and CAPTCHA_ERROR_PREFIX in (result.error or ""))
        )

    @property
    def requires_inline_worker(self) -> bool:
        return getattr(self._primary, "requires_inline_worker", False)


class HttpGoogleProvider:
    """Lightweight Google search via stealth HTTP + BeautifulSoup (CAPTCHA-safe)."""

    def __init__(self) -> None:
        self._parser = ParserService()
        self._session = StealthSession(
            impersonate=Config.HTTP_IMPERSONATE,
            timeout=Config.HTTP_DEFAULT_TIMEOUT,
            accept_language="en-AU,en;q=0.9",
        )

    def start(self) -> None:
        if Config.HTTP_WARMUP_GOOGLE:
            try:
                self._session.warmup_google()
            except StealthHttpError as exc:
                logger.warning("HTTP Google warmup skipped: %s", exc)
        logger.info("HTTP Google provider ready.")

    def stop(self) -> None:
        return

    def ensure_ready(self) -> None:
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
            if result.captcha and attempt < attempts:
                logger.warning(
                    "CAPTCHA on HTTP search for '%s' — resetting session (attempt %s).",
                    keyword,
                    attempt,
                )
                self._session.reset()
                if Config.HTTP_WARMUP_GOOGLE:
                    try:
                        self._session.warmup_google(force=True)
                    except StealthHttpError:
                        pass
                time.sleep(Config.RETRY_DELAY_SECONDS * attempt)
                continue
            if attempt < attempts:
                logger.warning(
                    "Retry HTTP search %s/%s for '%s'.",
                    attempt,
                    Config.MAX_RETRIES,
                    keyword,
                )
                time.sleep(Config.RETRY_DELAY_SECONDS * attempt)
        assert last is not None
        return last

    def _search_once(
        self, keyword: str, *, locality: str | None = None
    ) -> SearchResult:
        if Config.REQUEST_DELAY_SECONDS > 0:
            time.sleep(min(0.25, Config.REQUEST_DELAY_SECONDS * 0.15))
        location = resolve_search_location(keyword, locality=locality)
        url = build_google_search_url(keyword, location)
        try:
            result = self._session.fetch_google_search(url, timeout=45)
        except StealthHttpError as exc:
            logger.error("HTTP search failed for '%s': %s", keyword, exc)
            return SearchResult(keyword=keyword, parse_result=None, error=str(exc))

        if result.blocked:
            return SearchResult(
                keyword=keyword,
                parse_result=None,
                error=result.block_reason or f"{CAPTCHA_ERROR_PREFIX}: blocked",
                captcha=True,
            )

        html = result.text
        # Double-check — never parse a sorry page as "No pack"
        block_reason = detect_google_block(html, url=result.url)
        if block_reason:
            return SearchResult(
                keyword=keyword,
                parse_result=None,
                error=block_reason,
                captcha=True,
            )

        parse_result = self._parser.parse_html(html)
        parse_result.details["search_location"] = location.uule_location
        parse_result.details["location_source"] = location.source
        parse_result.details["provider"] = "http"
        logger.info(
            "HTTP search '%s' @ %s: local_pack=%s count=%s",
            keyword,
            location.locality,
            parse_result.found_label,
            parse_result.business_count,
        )
        return SearchResult(keyword=keyword, parse_result=parse_result, error=None)


class PlaywrightProvider:
    """Thin adapter around PlaywrightService for the SearchProvider protocol."""

    def __init__(self, playwright: PlaywrightService) -> None:
        self._pw = playwright

    @property
    def requires_inline_worker(self) -> bool:
        return True

    def start(self) -> None:
        self._pw.start()

    def stop(self) -> None:
        self._pw.stop()

    def ensure_ready(self) -> None:
        self._pw.ensure_ready()

    def reset_blocked_session(self) -> None:
        self._pw.reset_blocked_session()

    def search_with_retries(
        self,
        keyword: str,
        context: object | None = None,
        *,
        locality: str | None = None,
    ) -> SearchResult:
        result = self._pw.search_with_retries(
            keyword, context=context, locality=locality
        )
        # Annotate captcha clearly for queue soft-handling
        if result.error and CAPTCHA_ERROR_PREFIX in result.error:
            result.captcha = True
        return result


