"""Local Pack parser — accurate Yes/No + business names from Google AU SERPs."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from config import Config
from services.logging_service import get_logger
from utils.constants import CONSENT_BUTTON_SELECTORS, LOCAL_PACK_NAME_SELECTORS

logger = get_logger("processing")

# Prefer pack-scoped selectors (research: class names change, but pack roots +
# data-cid / role=heading near local widgets remain the most stable signals).
_EXTRACT_LOCAL_PACK_JS = r"""
() => {
  const clean = (t) => (t || "").replace(/\s+/g, " ").trim();
  const ignore = /^(sponsored|ad|ads|results|map|directions|website|call|hours|open|closed|more places|view all|see more|local results|places)$/i;
  const isReviewSnippet = (name) => /^["'“”].{12,}/.test(name) || /\b(reviews?|ratings?|stars?)\b/i.test(name);
  const seen = new Set();
  const names = [];

  const pushName = (raw) => {
    const name = clean(raw);
    if (!name || name.length < 2 || name.length > 120) return;
    if (ignore.test(name)) return;
    if (isReviewSnippet(name)) return;
    if (/^\d+(\.\d+)?$/.test(name)) return;
    if (/^\d+(\.\d+)?\s*\(/i.test(name)) return;
    if (/^\d+\s*(reviews?|ratings?)$/i.test(name)) return;
    if (/^(open|closed)\b/i.test(name)) return;
    const key = name.toLowerCase();
    if (seen.has(key)) return;
    seen.add(key);
    names.push(name);
  };

  const packRoots = [
    "div.VkpGBb",
    "div[data-local-attribute]",
    "div.rllt__details",
    "div.cXedhc",
    "g-card.ifM9O",
    "div.Nv2PK",
    "div.QNyqLb",
  ];

  const nameSelectors = [
    "div[role='heading']",
    ".qBF1Pd",
    "span.OSrXXb",
    ".OSrXXb",
    "div.dbg0pd",
    "a.vwVdIc div[role='heading']",
    "a[data-cid] .OSrXXb",
    "a[data-cid] div[role='heading']",
  ];

  // 1) Extract names ONLY inside known Local Pack containers
  for (const rootSel of packRoots) {
    document.querySelectorAll(rootSel).forEach((root) => {
      for (const sel of nameSelectors) {
        root.querySelectorAll(sel).forEach((el) => pushName(el.textContent));
      }
    });
    if (names.length >= 3) break;
  }

  // 2) data-cid place cards — ONLY inside pack roots (global a[data-cid]
  //    often matches Knowledge Panel / organic and caused false Yes names)
  if (names.length < 3) {
    for (const rootSel of packRoots) {
      document.querySelectorAll(rootSel).forEach((root) => {
        root.querySelectorAll("a[data-cid]").forEach((a) => {
          const label = a.getAttribute("aria-label") || "";
          if (label) pushName(label.split(/[·|]/)[0]);
          const heading = a.querySelector("div[role='heading'], .OSrXXb, .qBF1Pd");
          if (heading) pushName(heading.textContent);
        });
      });
      if (names.length >= 3) break;
    }
  }

  // 3) Local pack list items (rllt__link) — pack-scoped only
  if (names.length === 0) {
    document.querySelectorAll("a.rllt__link, div.rllt__details").forEach((el) => {
      const heading = el.querySelector("div[role='heading'], .OSrXXb, .qBF1Pd");
      if (heading) pushName(heading.textContent);
      else {
        const label = el.getAttribute("aria-label") || "";
        if (label) pushName(label.split(/[·|]/)[0]);
      }
    });
  }

  const mapPresent = !!(
    document.querySelector("#lu_map") ||
    document.querySelector("#localmap") ||
    document.querySelector("div[aria-label*='Map' i]") ||
    document.querySelector("a[href*='/maps/place']")
  );

  const localPackDom = !!(
    document.querySelector("div.VkpGBb") ||
    document.querySelector("div.rllt__details") ||
    document.querySelector("div[data-local-attribute]") ||
    document.querySelector("div.cXedhc") ||
    document.querySelector("g-card.ifM9O") ||
    document.querySelector("a.rllt__link")
  );

  const businessNames = names.slice(0, 3);
  // Accuracy rule: Local Pack "found" requires at least one business name
  const found = businessNames.length > 0;

  return {
    found,
    businessNames,
    businessCount: businessNames.length,
    mapPresent,
    localPackDom,
  };
}
"""


@dataclass
class LocalPackParseResult:
    """Structured result of Local Pack detection."""

    local_pack_found: bool
    business_count: int
    business_names: list[str] = field(default_factory=list)
    confidence: str = "low"
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def found_label(self) -> str:
        return "Yes" if self.local_pack_found else "No"

    @property
    def business_names_text(self) -> str:
        return "; ".join(self.business_names)


class ParserService:
    """
    Parse Google search results for Local Pack presence and business names.

    Research-backed rules (2026):
    - Prefer pack-scoped DOM extraction over global class scraping.
    - Require business names for Yes when REQUIRE_PACK_NAMES is enabled
      (avoids map-only false positives).
    """

    def parse_from_page(self, page: Any) -> LocalPackParseResult:
        try:
            self._try_accept_consent(page)

            extracted = page.evaluate(_EXTRACT_LOCAL_PACK_JS)
            names = list(extracted.get("businessNames") or [])
            map_present = bool(extracted.get("mapPresent"))
            local_pack_dom = bool(extracted.get("localPackDom"))

            if not names:
                names = self._extract_names_via_locators(page)

            names = self._dedupe_names(names)[:3]
            count = len(names)
            require_names = Config.REQUIRE_PACK_NAMES

            if count > 0:
                local_pack_found = True
                confidence = "high"
            elif not require_names and local_pack_dom and map_present:
                # Legacy soft-Yes (disabled by default — caused false positives)
                local_pack_found = True
                confidence = "medium"
                count = self._count_pack_cards(page) or 1
            else:
                local_pack_found = False
                confidence = "high" if (local_pack_dom or map_present) else "high"
                # Dom/map without names → No (accurate for "is there a pack with listings")
                count = 0
                names = []

            details = {
                "map_present": map_present,
                "local_pack_dom": local_pack_dom,
                "require_names": require_names,
            }
            logger.info(
                "Local Pack parse: found=%s count=%s names=%s confidence=%s map=%s dom=%s",
                local_pack_found,
                count if local_pack_found else 0,
                names,
                confidence,
                map_present,
                local_pack_dom,
            )
            return LocalPackParseResult(
                local_pack_found=local_pack_found,
                business_count=count if local_pack_found else 0,
                business_names=names if local_pack_found else [],
                confidence=confidence,
                details=details,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Parser failed unexpectedly: %s", exc)
            return LocalPackParseResult(
                local_pack_found=False,
                business_count=0,
                business_names=[],
                confidence="error",
                details={"error": str(exc)},
            )

    def parse_html(self, html: str) -> LocalPackParseResult:
        """Fallback HTML-string parser for offline / test usage."""
        names: list[str] = []
        try:
            from bs4 import BeautifulSoup
        except ImportError:
            BeautifulSoup = None  # type: ignore[assignment]

        if BeautifulSoup is not None:
            try:
                try:
                    soup = BeautifulSoup(html, "lxml")
                except Exception:
                    soup = BeautifulSoup(html, "html.parser")
                pack_roots = soup.select(
                    "div.VkpGBb, div[data-local-attribute], div.rllt__details, div.cXedhc, g-card.ifM9O, div.Nv2PK, div.QNyqLb"
                )
                name_selectors = [
                    "div[role='heading']",
                    ".qBF1Pd",
                    "span.OSrXXb",
                    ".OSrXXb",
                    "div.dbg0pd",
                    "a.vwVdIc div[role='heading']",
                    "a[data-cid] .OSrXXb",
                    "a[data-cid] div[role='heading']",
                ]
                for root in pack_roots:
                    for selector in name_selectors:
                        for element in root.select(selector):
                            text = (element.get_text() or "").strip()
                            text = re.sub(r"\s+", " ", text)
                            if text and text.lower() not in {n.lower() for n in names}:
                                names.append(text)
                                if len(names) >= 3:
                                    break
                        if len(names) >= 3:
                            break
                    if len(names) >= 3:
                        break
                if not names:
                    for element in soup.select("a.rllt__link, div.rllt__details"):
                        heading = element.select_one("div[role='heading'], .OSrXXb, .qBF1Pd")
                        if heading:
                            text = re.sub(r"\s+", " ", (heading.get_text() or "").strip())
                            if text and text.lower() not in {n.lower() for n in names}:
                                names.append(text)
                                if len(names) >= 3:
                                    break
                        elif element.has_attr("aria-label"):
                            label = element["aria-label"].split("|", 1)[0]
                            text = re.sub(r"\s+", " ", label.strip())
                            if text and text.lower() not in {n.lower() for n in names}:
                                names.append(text)
                                if len(names) >= 3:
                                    break
            except Exception:
                names = []

        if not names:
            for pattern in (
                r'data-cid="[^"]+"[^>]*>[\s\S]*?role="heading"[^>]*>([^<]{2,80})<',
                r'class="[^"]*(?:qBF1Pd|dbg0pd)[^"]*"[^>]*>([^<]{2,80})<',
            ):
                for match in re.finditer(pattern, html, flags=re.IGNORECASE):
                    name = re.sub(r"\s+", " ", match.group(1)).strip()
                    if name and name.lower() not in {n.lower() for n in names}:
                        names.append(name)
                    if len(names) >= 3:
                        break
                if len(names) >= 3:
                    break

        names = names[:3]
        found = len(names) > 0
        return LocalPackParseResult(
            local_pack_found=found,
            business_count=len(names) if found else 0,
            business_names=names if found else [],
            confidence="low",
            details={"mode": "html"},
        )

    def _try_accept_consent(self, page: Any) -> None:
        for selector in CONSENT_BUTTON_SELECTORS[:4]:
            try:
                locator = page.locator(selector).first
                if locator.count() > 0 and locator.is_visible(timeout=250):
                    locator.click(timeout=1000)
                    return
            except Exception:  # noqa: BLE001
                continue

    def _extract_names_via_locators(self, page: Any) -> list[str]:
        names: list[str] = []
        seen: set[str] = set()
        # Prefer pack-scoped selectors first
        scoped = (
            "div.VkpGBb div[role='heading']",
            "div.VkpGBb .qBF1Pd",
            "div.rllt__details div[role='heading']",
            "a[data-cid] div[role='heading']",
            "a.rllt__link div[role='heading']",
        ) + LOCAL_PACK_NAME_SELECTORS
        for selector in scoped:
            try:
                locator = page.locator(selector)
                total = min(locator.count(), 5)
                for i in range(total):
                    text = (locator.nth(i).inner_text(timeout=400) or "").strip()
                    text = re.sub(r"\s+", " ", text)
                    key = text.lower()
                    if not text or key in seen or len(text) < 2:
                        continue
                    if re.match(
                        r"^(sponsored|ad|map|directions|website|call)$", text, re.I
                    ):
                        continue
                    seen.add(key)
                    names.append(text)
                if len(names) >= 3:
                    break
            except Exception:  # noqa: BLE001
                continue
        return names[:3]

    def _count_pack_cards(self, page: Any) -> int:
        for selector in ("div.VkpGBb", "div.rllt__details", "a[data-cid]", "div.Nv2PK"):
            try:
                count = page.locator(selector).count()
                if 1 <= count <= 10:
                    return min(count, 3)
            except Exception:  # noqa: BLE001
                continue
        return 0

    @staticmethod
    def _dedupe_names(names: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in names:
            name = re.sub(r"\s+", " ", str(raw)).strip()
            key = name.lower()
            if len(name) < 2 or key in seen:
                continue
            seen.add(key)
            out.append(name)
        return out
