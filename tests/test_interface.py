"""Culorile stării comenzii, totalurile calculate și câmpurile de căutare.

JavaScript-ul (filtrare, actualizare pe loc) nu este rulat de aceste teste.
"""

from datetime import timedelta
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import User
from app.services import orders
from app.timeutils import local_today

from . import test_receiving

D = Decimal
TODAY = local_today()


@pytest.fixture
def world(app, make_user, login):
    return test_receiving.World(app, make_user, login)


def badge(world, order_id):
    """Eticheta stării din lista de comenzi și din pagina comenzii (trebuie să coincidă)."""
    found = []
    for url, start in (("/achizitii/", f'/achizitii/comenzi/{order_id}">'),
                       (f"/achizitii/comenzi/{order_id}", "<h1")):
        html = world.purchasing.get(url).get_data(as_text=True)
        part = html[html.index(start):]
        found.append(part[part.index('<span class="badge '):].split("</span>")[0])
    assert found[0] == found[1]
    return found[0].removeprefix('<span class="badge ').replace('">', ": ")


def on_time_order(world):
    with world.app.app_context():
        order = orders.create_order(
            db.session.get(User, world.users["purchasing"]), supplier_id=world.supplier,
            order_date=TODAY, expected_date=TODAY + timedelta(days=3), currency="RON",
            lines=[orders.LineData(world.p1, D("10"), D("1"))],
        )
        return order.id, order.lines[0].id


def test_order_status_colors(world):
    order_id, line_id = on_time_order(world)
    assert badge(world, order_id) == "text-bg-warning: deschisă"
    assert badge(world, world.order) == "text-bg-danger: deschisă / întârziată"

    world.receive({line_id: "4"}, order_id=order_id)
    assert badge(world, order_id) == "badge-orange: primită parțial"
    world.receive({world.l1: "4"})
    assert badge(world, world.order) == "text-bg-danger: primită parțial / întârziată"

    world.receive({world.l1: "6", world.l2: "5"})
    assert badge(world, world.order) == "text-bg-success: primită"

    other, _ = on_time_order(world)
    world.run(orders.cancel_order, other, "greșită", role="purchasing")
    assert badge(world, other) == "text-bg-secondary: anulată"


def totals(client, *rows):
    names = ("quantity", "unit_price", "vat_rate")
    query = {name: [row[index] for row in rows] for index, name in enumerate(names)}
    return client.get("/contabilitate/facturi/totaluri", query_string=query)


def test_totals_are_computed_like_at_verification(app, make_user, login):
    make_user("accounting")
    client = login("accounting@example.com")
    # TVA rotunjit pe linie: 0.01 de trei ori, nu 0.02 pe total. Rândul gol se ignoră.
    rows = [("1", "0,03", "19")] * 3 + [("", "", "")]
    assert totals(client, *rows).get_json() == {"net_total": "0,09", "vat_total": "0,03", "total": "0,12"}
    assert totals(client, ("100", "2", "21")).get_json() == {
        "net_total": "200,00", "vat_total": "42,00", "total": "242,00"
    }
    for row in (("abc", "2", "21"), ("1", "2", ""), ("1", "NaN", "21"), ("1", "2", "101"), ("", "", "")):
        response = totals(client, row)
        assert response.status_code == 200 and list(response.get_json()) == ["error"], row
    assert client.get("/contabilitate/facturi/totaluri?quantity=1").status_code == 400


def test_search_fields_are_on_the_pages(world, make_user, login):
    world.receive({world.l1: "4"})
    for client, url in ((world.warehouse, "/depozit/stoc"), (world.purchasing, "/achizitii/stoc")):
        html = client.get(url).get_data(as_text=True)
        assert 'id="stock-search"' in html and 'data-search="P1 Surub"' in html

    make_user("accounting")
    client = login("accounting@example.com")
    html = client.get(f"/contabilitate/facturi/noua?supplier_id={world.supplier}").get_data(as_text=True)
    assert 'id="order-search"' in html and 'id="order-date"' in html
    assert f'data-date="{(TODAY - timedelta(days=10)).isoformat()}"' in html
    assert f"supplier_id={world.supplier}&amp;order_id={world.order}" in html
    # Linkul "fără comandă" duce direct la formular.
    page = client.get(f"/contabilitate/facturi/noua?supplier_id={world.supplier}&order_id=")
    assert 'id="use-totals"' in page.get_data(as_text=True)
