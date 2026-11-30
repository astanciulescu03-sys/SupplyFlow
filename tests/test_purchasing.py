from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from threading import Barrier

import pytest

from app.extensions import db
from app.models import Product, PurchaseOrder, PurchaseOrderLine, Supplier, User
from app.services import catalog, orders
from app.services.errors import BusinessError
from app.services.numbers import parse_price, parse_quantity
from app.timeutils import local_today

TODAY = local_today()


@pytest.fixture
def data(app, make_user):
    """Un utilizator de la Achiziții, un furnizor și două produse."""
    user_id = make_user("purchasing")
    with app.app_context():
        actor = db.session.get(User, user_id)
        supplier = catalog.save_supplier(None, None, name="Alfa SRL", tax_id="RO 123", email="").id
        first = catalog.save_product(actor, None, sku="P1", name="Șurub", unit="buc").id
        second = catalog.save_product(actor, None, sku="P2", name="Vopsea", unit="l").id
    return {"user": user_id, "supplier": supplier, "p1": first, "p2": second}


@pytest.fixture
def client(data, login):
    return login("purchasing@example.com")


def form(data, *lines, **header):
    lines = lines or ((data["p1"], "10", "2,50"), (data["p2"], "1,5", "30.00"))
    values = {
        "supplier_id": data["supplier"],
        "order_date": (TODAY - timedelta(days=10)).isoformat(),
        "expected_date": (TODAY + timedelta(days=5)).isoformat(),
        "currency": "EUR",
        "line_id": [str(line[3]) if len(line) > 3 else "" for line in lines],
        "product_id": [str(line[0]) for line in lines],
        "quantity": [line[1] for line in lines],
        "unit_price": [line[2] for line in lines],
    }
    return values | header


def create(client, data, *lines, **header):
    response = client.post("/achizitii/comenzi/noua", data=form(data, *lines, **header))
    assert response.status_code == 302, response.get_data(as_text=True)
    return int(response.location.rsplit("/", 1)[1])


def load(app, order_id):
    """(comanda, liniile ei) citite din baza de date."""
    with app.app_context():
        order = db.session.get(PurchaseOrder, order_id)
        return order, list(order.lines)


def count(app, model):
    with app.app_context():
        return db.session.execute(db.select(db.func.count()).select_from(model)).scalar_one()


def overdue(app, today=None):
    with app.app_context():
        return [(line.id, rest) for line, rest in orders.overdue_lines(today)]


# --- numere -------------------------------------------------------------------


def test_numbers_are_exact_decimals():
    assert parse_quantity(" 1,125 ") == Decimal("1.125")
    assert parse_price("0") == Decimal("0")
    assert parse_price("19.90") == Decimal("19.90")


@pytest.mark.parametrize("text", ["", "0", "-1", "1,2345", "1.000,5", "1e3", "NaN", "1000000000", "abc"])
def test_bad_quantity(text):
    with pytest.raises(BusinessError):
        parse_quantity(text)


@pytest.mark.parametrize("text", ["", "-1", "1,005", "1.000", "Infinity"])
def test_bad_price(text):
    with pytest.raises(BusinessError):
        parse_price(text)


# --- creare -------------------------------------------------------------------


def test_create_order_with_several_lines(app, client, data, audit_rows):
    order_id = create(client, data)
    order, lines = load(app, order_id)
    assert order.number == f"PO-{(TODAY - timedelta(days=10)).year}-0001"
    assert (order.status, order.currency, order.created_by_id) == ("open", "EUR", data["user"])
    assert [(line.quantity, line.unit_price) for line in lines] == [
        (Decimal("10.000"), Decimal("2.50")), (Decimal("1.500"), Decimal("30.00"))
    ]
    entry = audit_rows("order_created")[0]
    assert entry.user_id == data["user"]
    assert entry.new_values["lines"][1]["quantity"] == "1.500"

    html = client.get(f"/achizitii/comenzi/{order_id}").get_data(as_text=True)
    assert "Alfa SRL" in html and "Vopsea" in html and "30,00" in html
    assert order.number in client.get("/achizitii/").get_data(as_text=True)


def test_numbers_are_sequential_per_year(app, client, data):
    old = {"order_date": "2025-03-01", "expected_date": "2025-04-01"}
    numbers = [load(app, create(client, data, **header))[0].number for header in (old, {}, old)]
    year = (TODAY - timedelta(days=10)).year
    assert numbers == ["PO-2025-0001", f"PO-{year}-0001", "PO-2025-0002"]


def test_concurrent_orders_get_different_numbers(app, data):
    workers = 5
    barrier = Barrier(workers)

    def make(_):
        with app.app_context():
            actor = db.session.get(User, data["user"])
            barrier.wait()
            return orders.create_order(
                actor, supplier_id=data["supplier"], order_date=date(2026, 1, 5),
                expected_date=date(2026, 1, 9), currency="RON",
                lines=[orders.LineData(data["p1"], Decimal("1"), Decimal("1"))],
            ).number

    with ThreadPoolExecutor(workers) as pool:
        numbers = list(pool.map(make, range(workers)))
    assert sorted(numbers) == [f"PO-2026-{n:04d}" for n in range(1, workers + 1)]


@pytest.mark.parametrize(
    "header",
    [
        {"supplier_id": ""},
        {"currency": "USD"},
        {"expected_date": (TODAY - timedelta(days=11)).isoformat()},
        {"order_date": "gresit"},
    ],
)
def test_invalid_header_is_refused(header, app, client, data):
    response = client.post("/achizitii/comenzi/noua", data=form(data, **header))
    assert response.status_code == 200
    assert count(app, PurchaseOrder) == 0


@pytest.mark.parametrize("line", [("", "1", "1"), ("999", "1", "1"), (None, "0", "1"), (None, "1", "-1"), ("", "", "")])
def test_invalid_lines_are_refused(line, app, client, data):
    product, quantity, price = line
    line = (data["p1"] if product is None else product, quantity, price)
    response = client.post("/achizitii/comenzi/noua", data=form(data, line))
    assert response.status_code == 200
    assert count(app, PurchaseOrder) == 0 and count(app, PurchaseOrderLine) == 0


# --- întârzieri ---------------------------------------------------------------


def test_overdue_starts_the_day_after_expected_date(app, client, data):
    expected = TODAY - timedelta(days=1)
    order_id = create(client, data, expected_date=expected.isoformat())
    _, lines = load(app, order_id)

    assert overdue(app, expected) == []
    assert overdue(app) == [(lines[0].id, Decimal("10.000")), (lines[1].id, Decimal("1.500"))]
    page = client.get("/achizitii/intarziate").get_data(as_text=True)
    assert "Șurub" in page and "Vopsea" in page
    assert "întârziată" in client.get("/achizitii/").get_data(as_text=True)


def test_order_due_today_is_not_overdue(app, client, data):
    create(client, data, expected_date=TODAY.isoformat())
    assert overdue(app) == []


def test_today_is_the_bucharest_day():
    assert local_today(datetime(2026, 1, 14, 22, 30)) == date(2026, 1, 15)
    assert local_today(datetime(2026, 7, 14, 20, 59)) == date(2026, 7, 14)


def test_partial_and_complete_lines(app, client, data, monkeypatch):
    order_id = create(client, data, expected_date=(TODAY - timedelta(days=1)).isoformat())
    _, lines = load(app, order_id)
    accepted = {lines[0].id: Decimal("4"), lines[1].id: Decimal("2")}  # a doua: peste comandă
    monkeypatch.setattr(orders, "accepted_quantities", lambda ids: accepted)
    assert overdue(app) == [(lines[0].id, Decimal("6.000"))]


def test_closing_and_reopening_lines(app, client, data, audit_rows):
    order_id = create(client, data, expected_date=(TODAY - timedelta(days=1)).isoformat())
    _, (first, second) = load(app, order_id)

    client.post(f"/achizitii/linii/{first.id}/inchide", data={"reason": "  "})
    assert load(app, order_id)[1][0].closed_reason is None

    client.post(f"/achizitii/linii/{first.id}/inchide", data={"reason": "nu mai vine"})
    assert [line_id for line_id, _ in overdue(app)] == [second.id]
    assert load(app, order_id)[0].status == "open"

    client.post(f"/achizitii/linii/{second.id}/inchide", data={"reason": "anulat de furnizor"})
    assert load(app, order_id)[0].status == "received"
    assert overdue(app) == []

    client.post(f"/achizitii/linii/{first.id}/redeschide")
    order, lines = load(app, order_id)
    assert order.status == "open" and lines[0].closed_reason is None
    assert [line_id for line_id, _ in overdue(app)] == [first.id]

    assert len(audit_rows("order_line_closed")) == 2
    reopened = audit_rows("order_line_reopened")[0]
    assert reopened.old_values["reason"] == "nu mai vine"


# --- editare și anulare -------------------------------------------------------


def test_edit_keeps_line_ids_and_audits_old_values(app, client, data, audit_rows):
    order_id = create(client, data)
    _, (first, _second) = load(app, order_id)
    changed = form(data, (data["p1"], "12", "2,60", first.id), (data["p2"], "3", "5"), currency="RON")
    assert client.post(f"/achizitii/comenzi/{order_id}/editare", data=changed).status_code == 302

    order, lines = load(app, order_id)
    assert order.currency == "RON"
    assert lines[0].id == first.id and lines[0].quantity == Decimal("12")
    assert len(lines) == 2 and count(app, PurchaseOrderLine) == 2
    entry = audit_rows("order_updated")[0]
    assert entry.old_values["currency"] == "EUR" and entry.new_values["currency"] == "RON"
    assert client.get(f"/achizitii/comenzi/{order_id}/editare").status_code == 200


def test_edit_cannot_take_a_line_from_another_order(app, client, data):
    first_order, other_order = create(client, data), create(client, data)
    foreign = load(app, other_order)[1][0].id
    client.post(f"/achizitii/comenzi/{first_order}/editare",
                data=form(data, (data["p1"], "99", "1", foreign)))
    assert load(app, other_order)[1][0].quantity == Decimal("10")
    assert len(load(app, first_order)[1]) == 2


def test_order_with_receipts_allows_only_the_expected_date(app, client, data, monkeypatch):
    order_id = create(client, data)
    monkeypatch.setattr(orders, "has_receipts", lambda order: True)

    client.post(f"/achizitii/comenzi/{order_id}/editare", data=form(data, currency="RON"))
    client.post(f"/achizitii/comenzi/{order_id}/anulare", data={"reason": "test"})
    with app.app_context():
        with pytest.raises(BusinessError):  # și direct în serviciu, nu doar în rută
            orders.update_order(
                db.session.get(User, data["user"]), order_id, supplier_id=data["supplier"],
                order_date=TODAY, expected_date=TODAY, currency="RON",
                lines=[orders.LineData(data["p1"], Decimal("1"), Decimal("1"))],
            )
    order, _ = load(app, order_id)
    assert (order.currency, order.status) == ("EUR", "open")

    new_date = TODAY + timedelta(days=30)
    client.post(f"/achizitii/comenzi/{order_id}/data", data={"expected_date": new_date.isoformat()})
    assert load(app, order_id)[0].expected_date == new_date


def test_cancel_needs_reason_and_is_final(app, client, data, audit_rows):
    order_id = create(client, data, expected_date=(TODAY - timedelta(days=1)).isoformat())
    _, lines = load(app, order_id)

    client.post(f"/achizitii/comenzi/{order_id}/anulare", data={"reason": ""})
    assert load(app, order_id)[0].status == "open"

    client.post(f"/achizitii/comenzi/{order_id}/anulare", data={"reason": "comandă greșită"})
    order, _ = load(app, order_id)
    assert (order.status, order.cancel_reason) == ("cancelled", "comandă greșită")
    assert overdue(app) == []
    assert audit_rows("order_cancelled")[0].new_values["reason"] == "comandă greșită"

    client.post(f"/achizitii/linii/{lines[0].id}/inchide", data={"reason": "x"})
    client.post(f"/achizitii/comenzi/{order_id}/data", data={"expected_date": TODAY.isoformat()})
    client.post(f"/achizitii/comenzi/{order_id}/editare", data=form(data, currency="RON"))
    order, after = load(app, order_id)
    assert after[0].closed_reason is None and order.currency == "EUR"
    assert order.expected_date == TODAY - timedelta(days=1)


# --- furnizori și produse -----------------------------------------------------


def test_catalog_create_edit_and_duplicates(app, client, data, audit_rows):
    client.post("/achizitii/furnizori/nou", data={"name": "Beta", "tax_id": "ro123", "email": ""})
    assert count(app, Supplier) == 1  # același cod fiscal, scris altfel
    client.post("/achizitii/produse/nou", data={"sku": "p1", "name": "Altul", "unit": "buc"})
    assert count(app, Product) == 2

    response = client.post(f"/achizitii/furnizori/{data['supplier']}",
                           data={"name": "Alfa Nou", "tax_id": "RO123", "email": "a@alfa.ro"})
    assert response.status_code == 302
    entry = audit_rows("supplier_updated")[0]
    assert entry.old_values["name"] == "Alfa SRL" and entry.new_values["name"] == "Alfa Nou"
    for url in ("/achizitii/furnizori", "/achizitii/produse", f"/achizitii/produse/{data['p1']}"):
        assert client.get(url).status_code == 200
    assert client.get("/achizitii/furnizori/999").status_code == 404


# --- drepturi -----------------------------------------------------------------


@pytest.mark.parametrize("role", ["warehouse", "accounting", "admin"])
def test_other_roles_get_403_on_every_purchasing_route(role, app, make_user, login):
    make_user(role)
    client = login(f"{role}@example.com")
    rules = [rule for rule in app.url_map.iter_rules() if rule.endpoint.startswith("purchasing.")]
    assert len(rules) >= 15
    for rule in rules:
        url = rule.rule
        for name in rule.arguments - set(rule.defaults or {}):
            url = url.replace(f"<int:{name}>", "1")
        for method in rule.methods & {"GET", "POST"}:
            assert client.open(url, method=method).status_code == 403, f"{method} {url}"
