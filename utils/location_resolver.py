"""Resolve Google search location (uule + geolocation) per keyword."""

from __future__ import annotations

import base64
import hashlib
import math
import random
import threading
from dataclasses import dataclass

from config import Config
from utils.query_builder import extract_locality


def build_uule(location: str) -> str:
    """
    Encode a Google ``uule`` location parameter.

    Canonical form: w+CAIQICI + base64(length_byte + location).
    """
    loc = (location or "").strip()
    if not loc:
        return ""
    raw = bytes([len(loc)]) + loc.encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return "w+CAIQICI" + encoded

# Approximate coordinates for common NSW suburbs (Local Pack geo bias).
_NSW_SUBURB_COORDS: dict[str, tuple[float, float]] = {
    "sydney": (-33.8688, 151.2093),
    "parramatta": (-33.8150, 151.0010),
    "chatswood": (-33.7969, 151.1830),
    "bondi junction": (-33.8915, 151.2507),
    "liverpool": (-33.9200, 150.9230),
    "stanmore": (-33.8945, 151.1636),
    "newtown": (-33.8978, 151.1790),
    "penrith": (-33.7507, 150.6942),
    "blacktown": (-33.7688, 150.9060),
    "hornsby": (-33.7020, 151.0990),
    "manly": (-33.7969, 151.2870),
    "cronulla": (-34.0550, 151.1530),
    "campbelltown": (-34.0650, 150.8140),
    "wollongong": (-34.4278, 150.8931),
    "newcastle": (-32.9283, 151.7817),
    "north sydney": (-33.8380, 151.2070),
    "surry hills": (-33.8847, 151.2108),
    "bankstown": (-33.9173, 151.0350),
    "hurstville": (-33.9677, 151.1010),
    "castle hill": (-33.7333, 151.0000),
    "ryde": (-33.8170, 151.1060),
    "mosman": (-33.8290, 151.2440),
    "randwick": (-33.9145, 151.2410),
    "marrickville": (-33.9100, 151.1560),
    "auburn": (-33.8490, 151.0330),
    "fairfield": (-33.8710, 150.9560),
    "sutherland": (-34.0010, 151.0570),
    "gordon": (-33.7550, 151.1510),
    "baulkham hills": (-33.7580, 150.9930),
    "dubbo": (-32.2569, 148.6011),
    "orange": (-33.2830, 149.1000),
    "bathurst": (-33.4190, 149.5780),
    "tamworth": (-31.0927, 150.9320),
    "coffs harbour": (-30.2963, 153.1157),
    "wagga wagga": (-35.1082, 147.3598),
    "albury": (-36.0737, 146.9135),
}


@dataclass(frozen=True)
class SearchLocation:
    """Resolved geo bias for one keyword search."""

    uule_location: str
    locality: str
    latitude: float
    longitude: float
    source: str  # keyword | pool | default

    @property
    def uule(self) -> str:
        return build_uule(self.uule_location)


class LocationResolver:
    """Single source of truth for per-search location rotation."""

    _GEO_SUFFIX = ",New South Wales,Australia"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pool = self._build_pool()
        self._pool_index = 0

    def resolve(
        self,
        keyword: str,
        *,
        locality: str | None = None,
    ) -> SearchLocation:
        mode = (Config.LOCATION_MODE or "keyword").strip().lower()
        raw_locality = (locality or extract_locality(keyword) or "").strip()

        if mode == "pool":
            return self._from_pool()

        if mode == "keyword" and raw_locality:
            return self._from_locality(raw_locality, source="keyword")

        if mode == "hybrid":
            if raw_locality:
                coords = _lookup_coords(raw_locality)
                if coords is not None:
                    return self._from_locality(raw_locality, source="keyword")
            return self._from_pool()

        # keyword mode with empty locality, or unknown mode
        if raw_locality:
            return self._from_locality(raw_locality, source="keyword")
        return self._from_pool()

    def geolocation_with_jitter(
        self,
        location: SearchLocation,
        *,
        jitter_meters: float | None = None,
    ) -> dict[str, float]:
        jitter = (
            Config.GEO_RANDOM_JITTER_METERS
            if jitter_meters is None
            else max(0.0, float(jitter_meters))
        )
        if jitter <= 0:
            return {
                "latitude": location.latitude,
                "longitude": location.longitude,
                "accuracy": Config.GEO_ACCURACY,
            }
        radius = random.uniform(0.0, jitter)
        bearing = random.uniform(0.0, 2 * math.pi)
        meters_per_degree = 111_319.9
        delta_lat = (radius * math.cos(bearing)) / meters_per_degree
        delta_lng = (radius * math.sin(bearing)) / (
            meters_per_degree * math.cos(math.radians(location.latitude))
        )
        return {
            "latitude": location.latitude + delta_lat,
            "longitude": location.longitude + delta_lng,
            "accuracy": max(20.0, Config.GEO_ACCURACY),
        }

    def _from_locality(self, locality: str, *, source: str) -> SearchLocation:
        lat, lng = _lookup_coords(locality) or (
            Config.GEO_LATITUDE,
            Config.GEO_LONGITUDE,
        )
        uule_location = f"{locality}{self._GEO_SUFFIX}"
        return SearchLocation(
            uule_location=uule_location,
            locality=locality,
            latitude=lat,
            longitude=lng,
            source=source,
        )

    def _from_pool(self) -> SearchLocation:
        with self._lock:
            if not self._pool:
                return self._from_locality("Sydney", source="default")
            entry = self._pool[self._pool_index % len(self._pool)]
            self._pool_index += 1
        locality = entry.split(",", 1)[0].strip() or "Sydney"
        lat, lng = _lookup_coords(locality) or (
            Config.GEO_LATITUDE,
            Config.GEO_LONGITUDE,
        )
        return SearchLocation(
            uule_location=entry,
            locality=locality,
            latitude=lat,
            longitude=lng,
            source="pool",
        )

    def _build_pool(self) -> list[str]:
        locations = list(Config.GOOGLE_UULE_LOCATIONS)
        if Config.GOOGLE_UULE_LOCATION:
            locations.insert(0, Config.GOOGLE_UULE_LOCATION)
        unique: list[str] = []
        seen: set[str] = set()
        for location in locations:
            key = location.casefold()
            if key and key not in seen:
                seen.add(key)
                unique.append(location)
        if not unique:
            unique.append(f"Sydney{self._GEO_SUFFIX}")
        random.shuffle(unique)
        return unique


def _lookup_coords(locality: str) -> tuple[float, float] | None:
    key = locality.strip().casefold()
    if key in _NSW_SUBURB_COORDS:
        return _NSW_SUBURB_COORDS[key]
    # Deterministic pseudo-coords for unknown suburbs (spread around NSW center).
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    lat_offset = (digest[0] / 255.0 - 0.5) * 4.0
    lng_offset = (digest[1] / 255.0 - 0.5) * 4.0
    return (-33.8688 + lat_offset, 151.2093 + lng_offset)


# Module-level singleton — keeps pool index consistent across Playwright + HTTP.
_default_resolver = LocationResolver()


def resolve_search_location(
    keyword: str,
    *,
    locality: str | None = None,
) -> SearchLocation:
    return _default_resolver.resolve(keyword, locality=locality)


def geolocation_for_location(
    location: SearchLocation,
    *,
    jitter_meters: float | None = None,
) -> dict[str, float]:
    return _default_resolver.geolocation_with_jitter(
        location, jitter_meters=jitter_meters
    )
