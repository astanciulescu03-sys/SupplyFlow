"""Zile lucrătoare în România: luni-vineri, fără sărbătorile legale (biblioteca holidays)."""

from datetime import date

import holidays

_ROMANIA = holidays.country_holidays("RO")


def is_working_day(day: date) -> bool:
    return day.weekday() < 5 and day not in _ROMANIA
