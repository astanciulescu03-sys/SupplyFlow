"""Timpii se salvează în UTC și se afișează în Europe/Bucharest."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

LOCAL_ZONE = ZoneInfo("Europe/Bucharest")


def utcnow():
    """Momentul curent în UTC, fără tzinfo (așa îl păstrează coloana DATETIME)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_local(value):
    return value.replace(tzinfo=timezone.utc).astimezone(LOCAL_ZONE)


def local_to_utc(value):
    """Transformă o oră introdusă de utilizator (București) în UTC, fără tzinfo."""
    return value.replace(tzinfo=LOCAL_ZONE).astimezone(timezone.utc).replace(tzinfo=None)


def local_today(now_utc=None):
    """Data de azi în București (nu data UTC)."""
    return to_local(now_utc or utcnow()).date()


def local_day_start_utc(day: date):
    """Începutul unei zile din București, exprimat în UTC."""
    start = datetime.combine(day, time.min, tzinfo=LOCAL_ZONE)
    return start.astimezone(timezone.utc).replace(tzinfo=None)


def local_day_range_utc(day: date):
    return local_day_start_utc(day), local_day_start_utc(day + timedelta(days=1))
