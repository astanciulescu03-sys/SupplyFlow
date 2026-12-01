"""Anunțarea schimbărilor fără reîncărcare. JavaScript-ul nu este rulat de aceste teste."""

import re
from datetime import timedelta
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import User
from app.services import invoices, orders, receiving, stock
from app.timeutils import local_today

from . import test_receiving

D = Decimal


@pytest.fixture
def world(app, make_user, login):
    return test_receiving.World(app, make_user, login)


def watched(client, page):
    """(versiunea pusă în pagină, versiunea cerută acum de la adresa din pagină)."""
    html = client.get(page).get_data(as_text=True)
    url = re.search(r'data-live-url="([^"]+)"', html).group(1)
    shown = re.search(r'data-live-version="([0-9a-f]{16})"', html).group(1)
    assert "/static/live-updates.js" in html
    return url, shown


def version(client, url):
    response = client.get(url)
    assert response.status_code == 200
    assert list(response.get_json()) == ["version"]
    return response.get_json()["version"]


def test_blocked_invoice_changes_when_the_goods_arrive(world, make_user, login):
    accounting_id = make_user("accounting")
    client = login("accounting@example.com")
    price = test_receiving.PRICE
    world.receive({world.l1: "4"})
    with world.app.app_context():
        invoice_id = invoices.create_invoice(db.session.get(User, accounting_id), invoices.InvoiceData(
            world.supplier, world.order, "F-1", local_today(), None, "RON",
            price * 10, D("0"), price * 10,
            [invoices.LineData("Surub", D("10"), price, D("0"), order_line_id=world.l1)],
        )).id
    detail_url, detail = watched(client, f"/contabilitate/facturi/{invoice_id}")
    list_url, listed = watched(client, "/contabilitate/")
    assert version(client, detail_url) == detail and version(client, list_url) == listed

    world.receive({world.l1: "2"})  # tot blocată, dar cantitatea disponibilă s-a schimbat
    middle = version(client, detail_url)
    assert middle != detail and version(client, list_url) == listed

    world.receive({world.l1: "4"})  # devine gata de aprobare
    assert version(client, detail_url) != middle
    assert version(client, list_url) != listed
    assert watched(client, f"/contabilitate/facturi/{invoice_id}")[1] == version(client, detail_url)


def test_stock_changes_are_seen_by_both_teams(world):
    world.receive({world.l1: "10"})
    pages = {
        world.warehouse: watched(world.warehouse, "/depozit/stoc"),
        world.purchasing: watched(world.purchasing, "/achizitii/stoc"),
    }
    for client, (url, shown) in pages.items():
        assert version(client, url) == shown
    world.run(stock.consume, token="a" * 32, product_id=world.p1, quantity=D("10"), reason="montaj")
    for client, (url, shown) in pages.items():
        assert version(client, url) != shown

    # O comandă nouă schimbă doar ce vede Achiziția (stocul rămâne același).
    warehouse = version(world.warehouse, "/depozit/stoc/versiune")
    purchasing = version(world.purchasing, "/achizitii/stoc/versiune")
    world.new_order(("5", world.p1))
    assert version(world.warehouse, "/depozit/stoc/versiune") == warehouse
    assert version(world.purchasing, "/achizitii/stoc/versiune") != purchasing


def test_menu_state_follows_the_data(world):
    def state():
        return world.purchasing.get("/achizitii/meniu/stare").get_json()

    html = world.purchasing.get("/achizitii/").get_data(as_text=True)
    assert 'data-menu-url="/achizitii/meniu/stare"' in html
    assert state() == {"pending": False, "empty_stock": False}
    receipt = world.receive({world.l1: "12"})
    assert state() == {"pending": True, "empty_stock": False}
    world.decide(world.lines(receipt)[1].id, accept=False)
    world.run(stock.consume, token="b" * 32, product_id=world.p1, quantity=D("10"), reason="x")
    assert state() == {"pending": False, "empty_stock": True}
    assert "data-menu-url" not in world.warehouse.get("/depozit/").get_data(as_text=True)
