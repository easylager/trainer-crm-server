from datetime import date

from scripts.laym_katok_schedule import (
    SEASON_END,
    SEASON_START,
    WEEKDAY_STARTS,
    WEEKEND_STARTS,
    generate_sessions,
    iter_session_starts,
    session_count,
)


def test_weekday_vs_weekend_starts() -> None:
    assert iter_session_starts(date(2026, 12, 21)) == WEEKDAY_STARTS  # Monday
    assert iter_session_starts(date(2026, 12, 19)) == WEEKEND_STARTS  # Saturday
    assert iter_session_starts(date(2027, 1, 7)) == WEEKEND_STARTS  # holiday Thu


def test_full_season_session_count() -> None:
    sessions = generate_sessions()
    assert session_count() == len(sessions)
    # 30 days: 12–17 Jan window mix computed empirically once
    assert len(sessions) == 288
    for row in sessions:
        assert row["date"] >= SEASON_START.isoformat()
        assert row["date"] <= SEASON_END.isoformat()


def test_season_bounds_only() -> None:
    one = generate_sessions(date(2026, 12, 19), date(2026, 12, 19))
    assert len(one) == len(WEEKEND_STARTS)
