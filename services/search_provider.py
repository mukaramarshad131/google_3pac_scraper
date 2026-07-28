"""Unified search providers for Local Pack data (API-first, no CAPTCHA)."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Protocol

from config import Config
from services.logging_service import get_logger
from services.parser_service import LocalPackParseResult
from services.playwright_service import CAPTCHA_ERROR_PREFIX, PlaywrightService, SearchResult

logger = get_logger("processing")


class SearchProvider(Protocol):
    """Interface used by the queue for one-keyword Local Pack lookups."""

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def ensure_ready(self) -> None: ...

    def search_with_retries(self, keyword: str, context: object | None = None) -> SearchResult: ...


@dataclass
class ProviderInfo:
    name: str
    ready: bool
    message: str


def get_provider_info() -> ProviderInfo:
    provider = (Config.SCRAPE_PROVIDER or "playwright").strip().lower()
    if Config.BATCH_COOLDOWN_MAX_SECONDS > 0:
        batch_note = (
            f"Auto batch every {Config.BATCH_KEYWORDS_MIN}–{Config.BATCH_KEYWORDS_MAX} "
            f"keywords with a {Config.BATCH_COOLDOWN_MIN_SECONDS:.0f}–"
            f"{Config.BATCH_COOLDOWN_MAX_SECONDS:.0f}s cooldown"
        )
    else:
        batch_note = "Sequential one-by-one (max speed, no batch cooldown)"
    if provider == "auto":
        if Config.SERPAPI_KEY:
            return ProviderInfo("serpapi", True, "SerpAPI (real Google Local Pack JSON)")
        if Config.GOOGLE_PLACES_API_KEY:
            return ProviderInfo(
                "places",
                True,
                "Google Places Text Search (CAPTCHA-free local businesses)",
            )
        return ProviderInfo("playwright", True, f"Browser scraping · {batch_note}")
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
    """Factory — Playwright by default; APIs only when keys are present and selected."""
    info = get_provider_info()
    logger.info("Search provider selected: %s (%s)", info.name, info.message)
    if info.name == "serpapi":
        return SerpApiProvider()
    if info.name == "places":
        return PlacesApiProvider()
    return PlaywrightProvider(playwright or PlaywrightService())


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

    def search_with_retries(self, keyword: str, context: object | None = None) -> SearchResult:
        del context
        last: SearchResult | None = None
        attempts = max(1, Config.MAX_RETRIES + 1)
        for attempt in range(1, attempts + 1):
            result = self._search_once(keyword)
            result.attempts = attempt
            if result.error is None and result.parse_result is not None:
                return result
            last = result
            if attempt < attempts:
                time.sleep(Config.RETRY_DELAY_SECONDS * attempt)
        assert last is not None
        return last

    def _search_once(self, keyword: str) -> SearchResult:
        if Config.REQUEST_DELAY_SECONDS > 0:
            time.sleep(Config.REQUEST_DELAY_SECONDS * 0.15)  # light pacing for API
        params = {
            "engine": "google",
            "q": keyword,
            "gl": Config.GOOGLE_GL,
            "hl": Config.GOOGLE_HL,
            "google_domain": "google.com.au",
            "api_key": Config.SERPAPI_KEY,
            "num": "10",
        }
        # Bias toward Sydney Inner West / NSW for Fletch Law research
        if Config.SERPAPI_LOCATION:
            params["location"] = Config.SERPAPI_LOCATION
        url = "https://serpapi.com/search.json?" + urllib.parse.urlencode(params)
        try:
            data = _http_get_json(url, timeout=45)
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
            details={"provider": "serpapi", "raw_count": len(local_results)},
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

    def search_with_retries(self, keyword: str, context: object | None = None) -> SearchResult:
        del context
        last: SearchResult | None = None
        attempts = max(1, Config.MAX_RETRIES + 1)
        for attempt in range(1, attempts + 1):
            result = self._search_once(keyword)
            result.attempts = attempt
            if result.error is None and result.parse_result is not None:
                return result
            last = result
            if attempt < attempts:
                time.sleep(Config.RETRY_DELAY_SECONDS * attempt)
        assert last is not None
        return last

    def _search_once(self, keyword: str) -> SearchResult:
        if Config.REQUEST_DELAY_SECONDS > 0:
            time.sleep(min(0.35, Config.REQUEST_DELAY_SECONDS * 0.2))
        body = {
            "textQuery": keyword,
            "languageCode": Config.GOOGLE_HL or "en",
            "regionCode": (Config.GOOGLE_GL or "au").upper(),
            "maxResultCount": 5,
            "locationBias": {
                "circle": {
                    "center": {
                        "latitude": Config.GEO_LATITUDE,
                        "longitude": Config.GEO_LONGITUDE,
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
            data = _http_post_json(url, body, headers=headers, timeout=40)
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
            details={"provider": "places", "raw_count": len(places)},
        )
        logger.info(
            "Places API '%s': local_pack=%s count=%s names=%s",
            keyword,
            parse.found_label,
            parse.business_count,
            names,
        )
        return SearchResult(keyword=keyword, parse_result=parse, error=None)


class PlaywrightProvider:
    """Thin adapter around PlaywrightService for the SearchProvider protocol."""

    def __init__(self, playwright: PlaywrightService) -> None:
        self._pw = playwright

    def start(self) -> None:
        self._pw.start()

    def stop(self) -> None:
        self._pw.stop()

    def ensure_ready(self) -> None:
        self._pw.ensure_ready()

    def search_with_retries(self, keyword: str, context: object | None = None) -> SearchResult:
        result = self._pw.search_with_retries(keyword, context=context)
        # Annotate captcha clearly for queue soft-handling
        if result.error and CAPTCHA_ERROR_PREFIX in result.error:
            result.captcha = True
        return result


def _http_get_json(url: str, timeout: int = 40) -> dict:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "GoogleLocalPackAnalyzer/1.0", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {body[:300]}") from exc


def _http_post_json(url: str, payload: dict, headers: dict, timeout: int = 40) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {body[:400]}") from exc
