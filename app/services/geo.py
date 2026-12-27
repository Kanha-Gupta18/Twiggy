"""Distance + ETA. ETA = prep_minutes + pickup buffer + travel(distance restaurant -> user)."""
from __future__ import annotations

import math

from app.config import settings

CITY_CENTERS: dict[str, tuple[float, float]] = {
    "bengaluru": (12.9716, 77.5946),
    "mumbai": (19.0760, 72.8777),
    "delhi": (28.6139, 77.2090),
    "hyderabad": (17.3850, 78.4867),
    "chennai": (13.0827, 80.2707),
    "pune": (18.5204, 73.8567),
}
CITY_ALIASES = {"bangalore": "bengaluru", "bombay": "mumbai", "new delhi": "delhi", "madras": "chennai"}


def canonical_city(city: str | None) -> str:
    if not city:
        return "Bengaluru"
    key = city.strip().lower()
    key = CITY_ALIASES.get(key, key)
    return key.title() if key in CITY_CENTERS else city.strip().title()


def user_coords(city: str | None, lat: float | None, lng: float | None) -> tuple[float, float]:
    if lat is not None and lng is not None:
        return lat, lng
    return CITY_CENTERS.get(canonical_city(city).lower(), CITY_CENTERS["bengaluru"])


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def travel_minutes(distance_km: float) -> int:
    return int(round(distance_km / max(settings.TRAVEL_KMPH, 1) * 60)) + settings.PICKUP_BUFFER_MIN


def eta_minutes(prep_minutes: int, distance_km: float) -> int:
    return int(prep_minutes) + travel_minutes(distance_km)
