from __future__ import annotations

import math

from . import config

# Approximate city centres: only used when a user has no coordinates of their own.
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "bengaluru": (12.9716, 77.5946),
    "mumbai": (19.0760, 72.8777),
    "delhi": (28.6139, 77.2090),
    "hyderabad": (17.3850, 78.4867),
    "chennai": (13.0827, 80.2707),
    "pune": (18.5204, 73.8567),
}
_ALIASES = {"bangalore": "bengaluru", "bombay": "mumbai", "new delhi": "delhi", "madras": "chennai"}


def city_key(city: str) -> str:
    k = (city or "").strip().lower()
    return _ALIASES.get(k, k)


def city_centre(city: str) -> tuple[float, float]:
    return CITY_CENTRES.get(city_key(city), CITY_CENTRES["bengaluru"])


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def travel_minutes(km: float) -> int:
    """Distance-based travel time, rounded up. Delivery ETA = prep_minutes + this."""
    return max(1, math.ceil(km * config.TRAVEL_MINUTES_PER_KM))
