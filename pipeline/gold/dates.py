"""Date dimension for the DFF weekly calendar.

DFF week 1 starts on 1989-09-14 and weeks run Thursday-Wednesday. A week is
flagged as a holiday week when one of the holidays the DFF manual lists in its
week decode table falls inside it (Halloween, Thanksgiving, Christmas,
New Year, Presidents Day, Easter, Memorial Day, 4th of July, Labor Day).
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

WEEK_EPOCH = date(1989, 9, 14)
MAX_WEEK = 400


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """n-th given weekday (Mon=0) of a month; n=-1 means the last one."""
    if n > 0:
        d = date(year, month, 1)
        d += timedelta(days=(weekday - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    d = nxt - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def easter(year: int) -> date:
    """Gregorian Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month = (h + l_ - 7 * m + 114) // 31
    day = (h + l_ - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def holidays(year: int) -> dict[date, str]:
    return {
        date(year, 1, 1): "New Year",
        _nth_weekday(year, 2, 0, 3): "Presidents Day",
        easter(year): "Easter",
        _nth_weekday(year, 5, 0, -1): "Memorial Day",
        date(year, 7, 4): "4th of July",
        _nth_weekday(year, 9, 0, 1): "Labor Day",
        date(year, 10, 31): "Halloween",
        _nth_weekday(year, 11, 3, 4): "Thanksgiving",
        date(year, 12, 25): "Christmas",
    }


def week_start(week: int) -> date:
    return WEEK_EPOCH + timedelta(days=7 * (week - 1))


def build_dim_date(max_week: int = MAX_WEEK) -> pd.DataFrame:
    hol: dict[date, str] = {}
    for y in range(WEEK_EPOCH.year, week_start(max_week).year + 2):
        hol.update(holidays(y))
    rows = []
    for w in range(1, max_week + 1):
        start = week_start(w)
        end = start + timedelta(days=6)
        names = [n for d, n in sorted(hol.items()) if start <= d <= end]
        rows.append({
            "date_key": int(start.strftime("%Y%m%d")),
            "week_id": w,
            "week_start_date": start,
            "week_end_date": end,
            "year": start.year,
            "quarter": (start.month - 1) // 3 + 1,
            "month": start.month,
            "month_name": start.strftime("%B"),
            "iso_week": start.isocalendar()[1],
            "is_holiday_week": bool(names),
            "holiday_name": ", ".join(names) if names else None,
        })
    return pd.DataFrame(rows)
