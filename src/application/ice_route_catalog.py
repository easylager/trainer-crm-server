"""Stable route positions and artwork, resolved against each database's own catalog."""

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.shared.venue_types import SKATING_VENUE_TYPES

THRESHOLDS = (1, 3, 5, 10, 20)
# Historical local profile URLs differ from the public /p/{city}/{slug}.
_SLUG_ALIASES = {
    "zamok": "tts-zamok",
    "minsk-junost": "katok-khk-yunost",
    "minsk-diamond": "tts-diamond-city",
    "chizhovka": "chizhovka-arena",
    "konkobezhnaya-arena": "konkobezhnyy-stadion",
    "ledby": "ledovyy-dvorets-sporta-minskoy-oblasti",
    "minsk-ledlife": "sdyushor-po-figurnomu-kataniyu",
    "minskarena": "minsk-arena",
    "mogilev-edinstva": "mogilev-katok-863",
}


@dataclass(frozen=True)
class Rink:
    id: int  # artwork index, never a database key
    city: str
    name: str
    address: str
    url: str
    rewards: list[str]

    @property
    def slug(self) -> str | None:
        return self.url.rsplit("/", 1)[1] if "/p/" in self.url else None


# The deployable manifest deliberately excludes all prototype sessions and GPS points.
_MANIFEST = Path(__file__).resolve().parents[2] / "data" / "ice-route.json"
RINKS = tuple(Rink(**row) for row in json.loads(_MANIFEST.read_text(encoding="utf-8")))


@dataclass(frozen=True)
class Venue:
    arena_id: int
    city: str
    address: str | None
    slug: str | None
    latitude: float | None
    longitude: float | None
    timezone: str | None
    schedule_mode: str | None

    @property
    def center(self) -> tuple[float, float] | None:
        lat, lon = self.latitude, self.longitude
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        return lat, lon


def _normalize(value: str) -> str:
    return value.casefold().replace("ё", "е").strip()


def _address(value: str, city: str) -> str:
    street = _normalize(value.split("·")[0].split("(")[0])
    street = street.removeprefix(city + ",").split(", " + city)[0]
    street = re.sub(r"\b(улица|ул|проспект|пр-т)\b", "", street)
    return re.sub(r"[^\w/]", "", street)


def _matches_url(rink: Rink, venue: Venue) -> bool:
    return bool(venue.slug and rink.slug and venue.slug in (rink.slug, _SLUG_ALIASES.get(rink.slug)))


def _match(rink: Rink, candidates: list[Venue]) -> Venue | None:
    # Luninets and Pruzhany have city URLs only. Never match on city alone.
    if rink.slug:
        for slug in (rink.slug, _SLUG_ALIASES.get(rink.slug)):
            matches = [v for v in candidates if slug and v.slug == slug]
            if matches:
                return matches[0] if len(matches) == 1 else None

    # Both buildings at 111 Pobediteley occur at the same address in older catalogs.
    if rink.slug in ("konkobezhnaya-arena", "minskarena"):
        return None
    city = _normalize(rink.city)
    address = _address(rink.address, city)
    matches = [v for v in candidates if v.address and _address(v.address, city) == address]
    return matches[0] if len(matches) == 1 else None


async def route_venues(session: AsyncSession) -> dict[int, Venue]:
    rows = await session.execute(
        text("""
            SELECT a.id, c.name, a.address, p.slug, a.latitude, a.longitude, p.timezone, p.schedule_mode
            FROM arenas a
            JOIN cities c ON c.id = a.city_id
            LEFT JOIN arena_profiles p ON p.arena_id = a.id
            WHERE c.country = 'BY' AND c.is_active AND a.is_active AND a.is_confirmed
              AND a.merged_into_arena_id IS NULL AND a.venue_type = ANY(:types)
              AND (p.status = 'published' OR p.arena_id IS NULL)
        """),
        {"types": list(SKATING_VENUE_TYPES)},
    )
    cities = defaultdict(list)
    for row in rows:
        venue = Venue(*row)
        cities[_normalize(venue.city)].append(venue)

    matched = {}
    for rink in RINKS:
        if venue := _match(rink, cities[_normalize(rink.city)]):
            matched[rink.id] = venue

    # Never expose the same visits under two positions. A profile URL wins
    # over another rink's address fallback, conflicting fallback matches are unsafe.
    counts = Counter(v.arena_id for v in matched.values())
    return {
        rink.id: venue
        for rink in RINKS
        if (venue := matched.get(rink.id)) and (counts[venue.arena_id] == 1 or _matches_url(rink, venue))
    }
