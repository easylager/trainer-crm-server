"""Окно напоминания и отметки визита в «Ледовом маршруте»."""

from datetime import datetime, timedelta

# Напоминание уходит, когда открывается отметка визита.
CHECKIN_BEFORE_START = timedelta(minutes=10)
CHECKIN_AFTER_END = timedelta(minutes=10)


def checkin_from(start: datetime) -> datetime:
    return start - CHECKIN_BEFORE_START


def checkin_until(end: datetime) -> datetime:
    return end + CHECKIN_AFTER_END
