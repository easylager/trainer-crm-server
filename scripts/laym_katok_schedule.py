"""Session grid for «Лайм-каток» (Минск, Manifest), season 2026-12-19 … 2027-01-17.

Poster / Instagram story (2026-12-14): 30 min sessions, 15 min break; weekday 7 slots;
weekend/holiday 13 slots; free entry and rental, 20 BYN deposit.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

SEASON_START = date(2026, 12, 19)
SEASON_END = date(2027, 1, 17)

WEEKDAY_STARTS: tuple[str, ...] = (
    "17:00",
    "17:45",
    "18:30",
    "19:15",
    "20:00",
    "20:45",
    "21:30",
)

WEEKEND_STARTS: tuple[str, ...] = (
    "12:15",
    "13:00",
    "13:45",
    "14:30",
    "15:15",
    "16:00",
    "16:45",
    "17:30",
    "18:15",
    "19:00",
    "19:45",
    "20:30",
    "21:15",
)

# Выходной график в праздничные будни (BY).
HOLIDAY_WEEKEND_GRID: frozenset[date] = frozenset(
    {
        date(2026, 12, 25),
        date(2027, 1, 1),
        date(2027, 1, 7),
    }
)

SCHEDULE_SOURCE = (
    "Instagram «Манифест» / лайм-каток, сторис с правилами и расписанием 2026-12-14; "
    "телефон площадки +375 29 340-05-40 (manifest.by/contacts)."
)


def _use_weekend_grid(day: date) -> bool:
    return day.weekday() >= 5 or day in HOLIDAY_WEEKEND_GRID


def iter_session_starts(day: date) -> tuple[str, ...]:
    return WEEKEND_STARTS if _use_weekend_grid(day) else WEEKDAY_STARTS


def generate_sessions(
    start: date = SEASON_START,
    end: date = SEASON_END,
) -> list[dict[str, str]]:
    if end < start:
        raise ValueError("end before start")
    out: list[dict[str, str]] = []
    day = start
    while day <= end:
        iso = day.isoformat()
        for start_hhmm in iter_session_starts(day):
            out.append({"date": iso, "start": start_hhmm})
        day += timedelta(days=1)
    return out


def build_manual_schedule_spec(arena_id: int) -> dict[str, Any]:
    return {
        "arena_id": arena_id,
        "source": SCHEDULE_SOURCE,
        "defaults": {
            "kind": "public_skate",
            "duration_minutes": 30,
            "price_adult": "0.00",
            "price_child": "0.00",
            "price_rental": "0.00",
            "capacity_note": "до 50 на льду",
        },
        "sessions": generate_sessions(),
    }


def session_count(
    start: date = SEASON_START,
    end: date = SEASON_END,
) -> int:
    return len(generate_sessions(start, end))
