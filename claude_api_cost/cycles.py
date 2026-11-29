"""Billing cycles that start on a configurable day of the month, in a chosen time zone.

tz = None means "this computer's local time zone" (daylight saving handled by the OS).
"""

from __future__ import annotations

import calendar
import sys
from datetime import datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def get_tz(name: str) -> tzinfo | None:
    if not name or name == "local":
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        hint = ' Windows has no time zone database for Python, so use "local" there.' if sys.platform == "win32" else ""
        raise ValueError(f'Unknown time zone "{name}" in config.json (timezone).{hint}') from None


def _midnight(year: int, month: int, day: int, tz: tzinfo | None) -> datetime:
    last = calendar.monthrange(year, month)[1]
    naive = datetime(year, month, min(day, last))
    return naive.astimezone() if tz is None else naive.replace(tzinfo=tz)


def _shift(year: int, month: int, delta: int) -> tuple[int, int]:
    idx = year * 12 + (month - 1) + delta
    return idx // 12, idx % 12 + 1


def cycle_for(ts: datetime, start_day: int, tz: tzinfo | None) -> tuple[datetime, datetime]:
    """Return [start, end) of the cycle containing ts (both tz-aware)."""
    local = ts.astimezone(tz) if tz is not None else ts.astimezone()
    start = _midnight(local.year, local.month, start_day, tz)
    if local < start:
        y, m = _shift(local.year, local.month, -1)
        start = _midnight(y, m, start_day, tz)
    y, m = _shift(start.year, start.month, 1)
    return start, _midnight(y, m, start_day, tz)


def label(start: datetime, end: datetime) -> str:
    return f"{start:%Y-%m-%d} to {(end - timedelta(days=1)):%Y-%m-%d}"


def recent(now: datetime, start_day: int, tz: tzinfo | None, n: int) -> list[tuple[datetime, datetime]]:
    """The n most recent cycles, newest first; the first contains `now`."""
    out = [cycle_for(now, start_day, tz)]
    while len(out) < n:
        out.append(cycle_for(out[-1][0] - timedelta(seconds=1), start_day, tz))
    return out
