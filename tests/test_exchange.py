from datetime import date
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import ExchangeRate
from app.services import exchange
from app.workdays import is_working_day

from .conftest import FIXTURES

D = Decimal
LATER = date(2026, 12, 15)  # un „azi” după toate datele din fișiere


@pytest.fixture
def rate(app, bnr):
    def get(day, today=LATER):
        with app.app_context():
            found = exchange.get_rate("EUR", day, today=today)
            return None if found is None else (found.value, found.date)

    return get


def test_working_days_follow_romanian_holidays():
    assert is_working_day(date(2026, 11, 27))
    assert not is_working_day(date(2026, 11, 28))  # sâmbătă
    assert not is_working_day(date(2026, 11, 30))  # Sfântul Andrei
    assert not is_working_day(date(2026, 12, 1))   # Ziua Națională
    assert is_working_day(date(2026, 12, 2))


def test_past_working_day_takes_that_days_rate(rate):
    assert rate(date(2026, 11, 26)) == (D("5.3200"), date(2026, 11, 26))


def test_weekend_takes_last_published(rate):
    assert rate(date(2026, 11, 22)) == (D("5.3000"), date(2026, 11, 20))


@pytest.mark.parametrize("today", [date(2026, 11, 28), date(2026, 11, 30), date(2026, 12, 1)])
def test_today_on_weekend_or_holiday_takes_last_published(rate, today):
    assert rate(today, today=today) == (D("5.3434"), date(2026, 11, 27))


def test_today_working_day_without_rate_waits(rate):
    assert rate(date(2026, 12, 2), today=date(2026, 12, 2)) is None


def test_today_with_published_rate(rate):
    assert rate(date(2026, 11, 27), today=date(2026, 11, 27)) == (D("5.3434"), date(2026, 11, 27))


def test_start_of_year_looks_in_previous_year(rate, bnr):
    assert rate(date(2026, 1, 2)) == (D("5.0985"), date(2025, 12, 31))
    assert bnr.calls == ["nbrfxrates.xml", "nbrfxrates2026.xml", "nbrfxrates2025.xml"]


def test_old_date_uses_the_yearly_archive(rate):
    assert rate(date(2025, 12, 30)) == (D("5.0800"), date(2025, 12, 30))


def test_future_date_has_no_rate(rate, bnr):
    assert rate(date(2026, 12, 20), today=date(2026, 12, 15)) is None
    assert bnr.calls == []


def test_bnr_down_means_pending(rate, bnr):
    bnr.down = True
    assert rate(date(2026, 11, 26)) is None


@pytest.mark.parametrize("response", [500, 404, b"<html><body>Prima pagina</body></html>", b"nu e xml", b""])
def test_bad_archive_never_falls_back_to_an_older_rate(rate, bnr, response):
    bnr.override["nbrfxrates2026.xml"] = response
    assert rate(date(2026, 1, 2)) is None
    assert "nbrfxrates2025.xml" not in bnr.calls


@pytest.mark.parametrize(
    "content",
    [
        b"<html></html>",
        b"<DataSet></DataSet>",
        b'<DataSet><Cube date="2026-11-27"><Rate currency="EUR">abc</Rate></Cube></DataSet>',
        b'<DataSet><Cube date="2026-11-27"><Rate currency="EUR">-5</Rate></Cube></DataSet>',
        b'<DataSet><Cube date="2026-11-27"><Rate currency="EUR">NaN</Rate></Cube></DataSet>',
        b'<DataSet><Cube date="ieri"><Rate currency="EUR">5</Rate></Cube></DataSet>',
        b'<?xml version="1.0"?><!DOCTYPE d [<!ENTITY a "5">]><DataSet><Cube date="2026-11-27">'
        b'<Rate currency="EUR">&a;</Rate></Cube></DataSet>',
    ],
)
def test_invalid_xml_is_refused(content):
    with pytest.raises(exchange.RateUnavailable):
        exchange.parse_rates(content)


@pytest.mark.parametrize("namespace", ['xmlns="http://www.bnr.ro/xsd"', 'xmlns="https://www.bnr.ro/xsd"', ""])
def test_parser_ignores_the_namespace(namespace):
    xml = f'<DataSet {namespace}><Body><Cube date="2026-11-27"><Rate currency="EUR">5.3434</Rate></Cube></Body></DataSet>'
    assert exchange.parse_rates(xml.encode()) == {date(2026, 11, 27): D("5.3434")}


def test_multiplier_is_applied():
    rates = exchange.parse_rates((FIXTURES / "nbrfxrates.xml").read_bytes(), currency="HUF")
    assert rates[date(2026, 11, 27)] == D("0.0144")  # 1.4442 pentru 100


def test_rates_are_cached_and_audited(app, rate, bnr, audit_rows):
    rate(date(2026, 11, 26))
    calls = len(bnr.calls)
    bnr.down = True
    assert rate(date(2026, 11, 26)) == (D("5.3200"), date(2026, 11, 26))
    assert len(bnr.calls) == calls
    with app.app_context():
        assert db.session.execute(db.select(db.func.count()).select_from(ExchangeRate)).scalar_one() == 4
    assert audit_rows("rates_imported")[0].new_values["currency"] == "EUR"


def test_ron_needs_no_network(app):
    with app.app_context():
        found = exchange.get_rate("RON", date(2026, 11, 28))
    assert (found.value, found.date, found.source) == (D("1"), date(2026, 11, 28), "RON")
