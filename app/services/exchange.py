"""Cursul BNR pentru data unei facturi.

Regulă de bază: dacă sursa nu răspunde sau răspunsul nu e valid, nu se presupune nimic -
get_rate() întoarce None și factura rămâne pending_rate.

Adresele au fost verificate la 30.11.2026. Vechea adresă www.bnr.ro/nbrfxrates.xml
redirecționează la prima pagină a site-ului, deci se folosește direct curs.bnr.ro.
"""

import logging
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import requests
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from sqlalchemy.dialects.mysql import insert as mysql_insert

from ..extensions import db
from ..models import ExchangeRate
from ..timeutils import local_today
from ..workdays import is_working_day
from . import audit

DAILY_URL = "https://curs.bnr.ro/nbrfxrates.xml"
YEAR_URL = "https://curs.bnr.ro/files/xml/years/nbrfxrates{year}.xml"
TIMEOUT_SECONDS = 10
MAX_BYTES = 5_000_000

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Rate:
    value: Decimal
    date: date
    source: str


class RateUnavailable(Exception):
    pass


def _local_name(tag):
    """Numele etichetei fără namespace, indiferent dacă acesta e http sau https."""
    return tag.rsplit("}", 1)[-1]


def parse_rates(content, currency="EUR"):
    """{data: curs pentru o unitate} din XML-ul BNR."""
    try:
        root = ElementTree.fromstring(content)
        if _local_name(root.tag) != "DataSet":
            raise RateUnavailable("Răspunsul nu este fișierul de cursuri BNR.")
        rates = {}
        for cube in root.iter():
            if _local_name(cube.tag) != "Cube":
                continue
            day = date.fromisoformat(cube.attrib["date"])
            for item in cube:
                if _local_name(item.tag) != "Rate" or item.attrib.get("currency") != currency:
                    continue
                multiplier = int(item.attrib.get("multiplier", "1"))
                value = Decimal(item.text.strip())
                if not value.is_finite() or value <= 0 or multiplier <= 0:
                    raise RateUnavailable("Curs invalid în răspunsul BNR.")
                rates[day] = (value / multiplier).quantize(Decimal("0.0001"), ROUND_HALF_UP)
    except (ElementTree.ParseError, DefusedXmlException, KeyError, ValueError,
            AttributeError, InvalidOperation) as error:
        raise RateUnavailable("XML invalid de la BNR.") from error
    if not rates:
        raise RateUnavailable(f"Fișierul BNR nu conține cursuri {currency}.")
    return rates


def _download(url, currency):
    try:
        response = requests.get(url, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
    except requests.RequestException as error:
        raise RateUnavailable(f"BNR nu răspunde: {url}") from error
    if len(response.content) > MAX_BYTES:
        raise RateUnavailable("Răspuns BNR neașteptat de mare.")
    return parse_rates(response.content, currency)


def _store(currency, rates, source):
    """Salvează în cache zilele noi."""
    rows = [{"currency": currency, "rate_date": day, "value": value, "source": source}
            for day, value in rates.items()]
    known = set(db.session.execute(
        db.select(ExchangeRate.rate_date).where(
            ExchangeRate.currency == currency, ExchangeRate.rate_date.in_(list(rates))
        )
    ).scalars())
    new = [row for row in rows if row["rate_date"] not in known]
    if not new:
        return
    # Dacă altă cerere a salvat aceeași zi între timp, valoarea existentă rămâne.
    statement = mysql_insert(ExchangeRate).values(new)
    db.session.execute(statement.on_duplicate_key_update(value=ExchangeRate.value))
    days = sorted(row["rate_date"] for row in new)
    audit.record("rates_imported", "exchange_rate", new={
        "currency": currency, "days": len(days), "from": days[0].isoformat(),
        "to": days[-1].isoformat(), "source": source,
    })
    db.session.commit()


def _cached(currency, day):
    row = db.session.execute(
        db.select(ExchangeRate).where(
            ExchangeRate.currency == currency, ExchangeRate.rate_date == day
        )
    ).scalar_one_or_none()
    return Rate(row.value, row.rate_date, row.source) if row else None


def _last_up_to(rates, day, source):
    days = [item for item in rates if item <= day]
    return Rate(rates[max(days)], max(days), source) if days else None


def _published_rate(currency, day):
    """Ultimul curs publicat până la ziua cerută, inclusiv; None dacă nu există."""
    daily = _download(DAILY_URL, currency)
    _store(currency, daily, DAILY_URL)
    if max(daily) <= day:
        return _last_up_to(daily, day, DAILY_URL)

    # Data e mai veche decât ultima publicare: se caută în arhiva anului, apoi în anul anterior.
    for year in (day.year, day.year - 1):
        url = YEAR_URL.format(year=year)
        rates = _download(url, currency)
        _store(currency, rates, url)
        if found := _last_up_to(rates, day, url):
            return found
    return None


def get_rate(currency, day, today=None):
    """Cursul pentru o factură cu data `day`, sau None dacă factura trebuie să aștepte.

    Face apeluri în rețea și poate salva în cache: se apelează înainte de a bloca rânduri.
    """
    if currency == "RON":
        return Rate(Decimal("1"), day, "RON")
    today = today or local_today()
    if day > today:
        return None
    if cached := _cached(currency, day):
        return cached
    try:
        rate = _published_rate(currency, day)
    except RateUnavailable as error:
        log.warning("Curs indisponibil pentru %s: %s", day, error)
        return None
    # Azi, în zi lucrătoare, cursul de azi încă nepublicat: nu se folosește cel de ieri.
    if rate and day == today and rate.date != day and is_working_day(day):
        return None
    return rate
