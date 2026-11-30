from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from time import sleep
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.extensions import db
from app.models import (
    PurchaseOrder,
    PurchaseOrderLine,
    Receipt,
    ReceiptLine,
    StockMovement,
    User,
)
from app.services import catalog, orders, receiving
from app.services.errors import BusinessError
from app.timeutils import local_today, to_local, utcnow

TODAY = local_today()
PRICE = Decimal("1234.56")  # un preț ușor de recunoscut dacă ajunge într-o pagină
D = Decimal


class World:
    """Date de pornire: utilizatori, un furnizor, două produse și o comandă (10 și 5)."""

    def __init__(self, app, make_user, login):
        self.app = app
        self.users = {role: make_user(role) for role in ("purchasing", "warehouse")}
        with app.app_context():
            actor = db.session.get(User, self.users["purchasing"])
            self.supplier = catalog.save_supplier(actor, None, name="Alfa", tax_id="RO1", email="").id
            self.p1 = catalog.save_product(actor, None, sku="P1", name="Surub", unit="buc").id
            self.p2 = catalog.save_product(actor, None, sku="P2", name="Vopsea", unit="l").id
        self.order, (self.l1, self.l2) = self.new_order(("10", self.p1), ("5", self.p2))
        self.warehouse = login("warehouse@example.com")
        self.purchasing = login("purchasing@example.com")

    def new_order(self, *lines):
        with self.app.app_context():
            order = orders.create_order(
                db.session.get(User, self.users["purchasing"]),
                supplier_id=self.supplier, order_date=TODAY - timedelta(days=10),
                expected_date=TODAY - timedelta(days=1), currency="RON",
                lines=[orders.LineData(product, D(quantity), PRICE) for quantity, product in lines],
            )
            return order.id, [line.id for line in order.lines]

    def run(self, function, *args, role="warehouse", **kwargs):
        with self.app.app_context():
            result = function(db.session.get(User, self.users[role]), *args, **kwargs)
            return result

    def receive(self, quantities=None, extras=(), order=True, **kwargs):
        data = {
            "token": uuid4().hex,
            "received_at": utcnow() - timedelta(minutes=1),
            "order_id": self.order if order else None,
            "supplier_id": None if order else self.supplier,
            "order_quantities": {line: D(value) for line, value in (quantities or {}).items()},
            "extras": list(extras),
        } | kwargs
        with self.app.app_context():
            actor = db.session.get(User, self.users["warehouse"])
            receipt, _ = receiving.create_receipt(actor, **data)
            return receipt.id

    def decide(self, line_id, accept=True, **kwargs):
        self.run(receiving.decide_line, line_id, role="purchasing",
                 accept=accept, reason="verificat", **kwargs)

    def lines(self, receipt_id):
        with self.app.app_context():
            query = db.select(ReceiptLine).where(ReceiptLine.receipt_id == receipt_id).order_by(ReceiptLine.id)
            return db.session.execute(query).scalars().all()

    def summary(self, receipt_id):
        return [(line.order_line_id, line.quantity, line.status) for line in self.lines(receipt_id)]

    def stock(self):
        with self.app.app_context():
            return {product.id: total for product, total in receiving.stock_levels()}

    def status(self, order_id=None):
        with self.app.app_context():
            return db.session.get(PurchaseOrder, order_id or self.order).status

    def accepted(self, *line_ids):
        with self.app.app_context():
            found = orders.accepted_quantities(list(line_ids))
            return [found.get(line_id, 0) for line_id in line_ids]

    def count(self, model):
        with self.app.app_context():
            return db.session.execute(db.select(db.func.count()).select_from(model)).scalar_one()


@pytest.fixture
def world(app, make_user, login):
    return World(app, make_user, login)


def test_database_uses_read_committed(app):
    with app.app_context():
        assert db.session.execute(text("SELECT @@transaction_isolation")).scalar_one() == "READ-COMMITTED"


# --- tranșe, lipsă, surplus ---------------------------------------------------


def test_delivery_in_instalments(world, audit_rows):
    first = world.receive({world.l1: "4"})
    assert world.summary(first) == [(world.l1, D("4"), "accepted")]
    assert world.status() == "partially_received"
    assert world.stock() == {world.p1: D("4")}
    with world.app.app_context():  # lipsa rămâne întârziată
        assert [(line.id, rest) for line, rest in orders.overdue_lines()] == [
            (world.l1, D("6")), (world.l2, D("5"))
        ]

    world.receive({world.l1: "6", world.l2: "5"})
    assert world.status() == "received"
    assert world.stock() == {world.p1: D("10"), world.p2: D("5")}
    with world.app.app_context():
        assert orders.overdue_lines() == []
    assert len(audit_rows("receipt_created")) == 2


def test_surplus_is_split_and_waits_for_a_decision(world):
    receipt = world.receive({world.l1: "13.5"})
    assert world.summary(receipt) == [
        (world.l1, D("10"), "accepted"), (world.l1, D("3.5"), "pending")
    ]
    assert world.stock() == {world.p1: D("10")}

    world.decide(world.lines(receipt)[1].id, accept=True)
    assert world.stock() == {world.p1: D("13.5")}
    assert world.accepted(world.l1) == [D("13.5")]  # surplusul acceptat se poate factura


def test_rejected_surplus_never_enters_stock(world, audit_rows):
    receipt = world.receive({world.l1: "12"})
    pending = world.lines(receipt)[1].id
    world.decide(pending, accept=False)
    assert world.stock() == {world.p1: D("10")}
    assert world.accepted(world.l1) == [D("10")]
    assert audit_rows("receipt_line_rejected")[0].new_values["reason"] == "verificat"
    with pytest.raises(BusinessError):  # o singură decizie
        world.decide(pending, accept=True)
    assert world.count(StockMovement) == 1


def test_decision_needs_a_reason(world):
    pending = world.lines(world.receive({world.l1: "12"}))[1].id
    with pytest.raises(BusinessError):
        world.run(receiving.decide_line, pending, role="purchasing", accept=True, reason=" ")
    assert world.stock() == {world.p1: D("10")}


def test_goods_on_a_closed_line_wait(world):
    world.run(orders.close_line, world.l1, "nu mai vine", role="purchasing")
    receipt = world.receive({world.l1: "2"})
    assert world.summary(receipt) == [(world.l1, D("2"), "pending")]
    assert world.stock() == {}


# --- marfă necomandată --------------------------------------------------------


def test_unordered_goods_need_a_product_before_accept(world):
    receipt = world.receive(
        order=False, extras=[receiving.ExtraLine(D("3"), description="Cutie fără etichetă")]
    )
    [line] = world.lines(receipt)
    assert (line.status, line.product_id, line.order_line_id) == ("pending", None, None)

    with pytest.raises(BusinessError):
        world.decide(line.id, accept=True)
    world.decide(line.id, accept=True, product_id=world.p2)
    assert world.stock() == {world.p2: D("3")}


def test_unordered_goods_without_product_can_be_returned(world):
    receipt = world.receive(order=False, extras=[receiving.ExtraLine(D("1"), description="Greșit")])
    world.decide(world.lines(receipt)[0].id, accept=False)
    assert world.stock() == {}


def test_unordered_goods_need_product_or_description(world):
    with pytest.raises(BusinessError):
        world.receive(order=False, extras=[receiving.ExtraLine(D("1"), description="  ")])
    assert world.count(Receipt) == 0


def test_regularization_links_goods_to_a_new_order(world, audit_rows):
    receipt = world.receive(order=False, extras=[receiving.ExtraLine(D("7"), product_id=world.p2)])
    [line] = world.lines(receipt)
    with pytest.raises(BusinessError):  # încă în așteptare
        world.run(receiving.create_regularization, role="purchasing",
                  prices={line.id: D("2")}, currency="EUR")
    world.decide(line.id)

    page = world.purchasing.post(
        "/achizitii/regularizare",
        data={"line_id": [str(line.id)], f"price_{line.id}": "2,50", "currency": "EUR"},
    )
    assert page.status_code == 302
    order_id = int(page.location.rsplit("/", 1)[1])
    [linked] = world.lines(receipt)
    assert linked.order_line_id is not None
    assert world.status(order_id) == "received"
    assert world.accepted(linked.order_line_id) == [D("7")]
    assert world.stock() == {world.p2: D("7")}  # regularizarea nu mișcă stocul
    assert audit_rows("regularization_created")[0].new_values["lines"][0]["unit_price"] == "2.50"
    with pytest.raises(BusinessError):  # nu de două ori
        world.run(receiving.create_regularization, role="purchasing",
                  prices={line.id: D("2")}, currency="EUR")


def test_regularization_has_a_single_supplier(world):
    with world.app.app_context():
        other = catalog.save_supplier(None, None, name="Beta", tax_id="RO2", email="").id
    receipts = [
        world.receive(order=False, extras=[receiving.ExtraLine(D("1"), product_id=world.p1)], supplier_id=s)
        for s in (world.supplier, other)
    ]
    ids = [world.lines(receipt)[0].id for receipt in receipts]
    for line_id in ids:
        world.decide(line_id)
    with pytest.raises(BusinessError):
        world.run(receiving.create_regularization, role="purchasing",
                  prices={line_id: D("1") for line_id in ids}, currency="RON")
    assert world.count(PurchaseOrder) == 1


# --- anulare ------------------------------------------------------------------


def test_cancel_reverses_stock_and_status(world, audit_rows):
    receipt = world.receive({world.l1: "12", world.l2: "5"})
    world.decide(world.lines(receipt)[1].id)  # surplusul acceptat se inversează și el
    assert world.status() == "received"

    with pytest.raises(BusinessError):
        world.run(receiving.cancel_receipt, receipt, "")
    world.run(receiving.cancel_receipt, receipt, "numărat greșit")

    assert world.stock() == {world.p1: D("0"), world.p2: D("0")}
    assert world.status() == "open"
    assert world.accepted(world.l1, world.l2) == [0, 0]
    assert world.count(StockMovement) == 6  # nimic șters: 3 intrări și 3 ieșiri
    assert audit_rows("receipt_cancelled")[0].new_values == {"reason": "numărat greșit"}
    with pytest.raises(BusinessError):
        world.run(receiving.cancel_receipt, receipt, "încă o dată")


def test_pending_lines_of_a_cancelled_receipt_disappear(world):
    receipt = world.receive({world.l1: "12"})
    pending = world.lines(receipt)[1].id
    world.run(receiving.cancel_receipt, receipt, "greșit")
    with world.app.app_context():
        assert receiving.pending_lines() == []
    with pytest.raises(BusinessError):
        world.decide(pending)


def test_receipts_lock_the_order_until_cancelled(world):
    receipt = world.receive({world.l1: "1"})
    with pytest.raises(BusinessError):
        world.run(orders.cancel_order, world.order, "x", role="purchasing")
    page = world.purchasing.get(f"/achizitii/comenzi/{world.order}/editare")
    assert page.status_code == 302

    world.run(receiving.cancel_receipt, receipt, "greșit")
    with pytest.raises(BusinessError):  # linia din istoricul recepției nu se poate scoate
        world.run(
            orders.update_order, world.order, role="purchasing", supplier_id=world.supplier,
            order_date=TODAY, expected_date=TODAY, currency="RON",
            lines=[orders.LineData(world.p2, D("5"), PRICE, id=world.l2)],
        )
    world.run(orders.cancel_order, world.order, "renunțăm", role="purchasing")
    assert world.status() == "cancelled"
    with pytest.raises(BusinessError):
        world.receive({world.l1: "1"})


# --- validări și dublu submit -------------------------------------------------


def test_receipt_validations(world):
    other_order, (foreign,) = world.new_order(("1", world.p1))
    for kwargs in (
        {"quantities": {}},
        {"quantities": {world.l1: "1"}, "received_at": utcnow() + timedelta(hours=1)},
        {"quantities": {foreign: "1"}},
        {"quantities": {world.l1: "1"}, "token": "scurt"},
    ):
        with pytest.raises(BusinessError):
            world.receive(**kwargs)
    assert world.count(Receipt) == 0 and world.count(StockMovement) == 0


def form_data(world, token, quantity="3"):
    received = (to_local(utcnow()) - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M")
    return {"token": token, "received_at": received, f"qty_{world.l1}": quantity}


def test_submitting_the_same_form_twice_saves_once(world):
    url = f"/depozit/comenzi/{world.order}/receptie"
    data = form_data(world, uuid4().hex, "2,5")
    first, second = world.warehouse.post(url, data=data), world.warehouse.post(url, data=data)
    assert first.status_code == second.status_code == 302
    assert first.location == second.location
    assert world.count(Receipt) == 1
    assert world.stock() == {world.p1: D("2.5")}


def test_form_still_works_if_the_order_was_completed_meanwhile(world):
    world.receive({world.l1: "10", world.l2: "5"})
    url = f"/depozit/comenzi/{world.order}/receptie"
    assert world.warehouse.get(url).status_code == 404
    assert world.warehouse.post(url, data=form_data(world, uuid4().hex)).status_code == 302
    assert world.stock()[world.p1] == D("10")  # totul a intrat în așteptare


def test_warehouse_form_with_unordered_goods(world):
    data = form_data(world, uuid4().hex) | {
        "extra_product_id": ["", str(world.p2)],
        "extra_description": ["Ceva necunoscut", ""],
        "extra_quantity": ["1", "2"],
    }
    response = world.warehouse.post(f"/depozit/comenzi/{world.order}/receptie", data=data)
    assert response.status_code == 302
    receipt = int(response.location.rsplit("/", 1)[1])
    assert [line.status for line in world.lines(receipt)] == ["accepted", "pending", "pending"]


# --- concurență ---------------------------------------------------------------


def in_parallel(world, task, workers=2):
    """Rulează aceeași operație simultan, fiecare cu sesiunea ei."""
    barrier = Barrier(workers)

    def worker(_):
        with world.app.app_context():
            barrier.wait()
            try:
                return task()
            except BusinessError as error:
                db.session.rollback()
                return error

    with ThreadPoolExecutor(workers) as pool:
        return list(pool.map(worker, range(workers)))


def test_two_simultaneous_receipts_do_not_accept_more_than_ordered(world, monkeypatch):
    # Întârziere după citirea cantităților: fără blocarea comenzii, ambele ar citi „0 primit”.
    read = orders.accepted_quantities

    def slow_read(line_ids):
        result = read(line_ids)
        sleep(0.3)
        return result

    monkeypatch.setattr(orders, "accepted_quantities", slow_read)

    def task():
        actor = db.session.get(User, world.users["warehouse"])  # citire înainte de blocare
        receiving.create_receipt(
            actor, token=uuid4().hex, received_at=utcnow(), order_id=world.order,
            order_quantities={world.l1: D("10")},
        )

    assert in_parallel(world, task) == [None, None]
    assert world.accepted(world.l1) == [D("10")]
    assert world.stock() == {world.p1: D("10")}
    with world.app.app_context():
        statuses = db.session.execute(db.select(ReceiptLine.status).order_by(ReceiptLine.status)).scalars().all()
    assert statuses == ["accepted", "pending"]


def test_simultaneous_double_submit_saves_once(world):
    token = uuid4().hex

    def task():
        actor = db.session.get(User, world.users["warehouse"])
        return receiving.create_receipt(
            actor, token=token, received_at=utcnow(), order_id=world.order,
            order_quantities={world.l1: D("2")},
        )[1]

    assert sorted(in_parallel(world, task)) == [False, True]
    assert world.count(Receipt) == 1 and world.stock() == {world.p1: D("2")}


def test_simultaneous_decisions_move_stock_once(world):
    pending = world.lines(world.receive({world.l1: "12"}))[1].id

    def task():
        actor = db.session.get(User, world.users["purchasing"])
        receiving.decide_line(actor, pending, accept=True, reason="ok")

    results = in_parallel(world, task)
    assert sum(isinstance(result, BusinessError) for result in results) == 1
    assert world.stock() == {world.p1: D("12")}


# --- drepturi și prețuri ------------------------------------------------------


def test_warehouse_never_receives_prices(world):
    receipt = world.receive({world.l1: "4"}, extras=[receiving.ExtraLine(D("1"), product_id=world.p2)])
    urls = [
        "/depozit/",
        f"/depozit/comenzi/{world.order}/receptie",
        "/depozit/receptii/noua",
        "/depozit/receptii",
        f"/depozit/receptii/{receipt}",
        "/depozit/stoc",
    ]
    # Și pagina cu eroare, care reafișează formularul.
    pages = [world.warehouse.get(url) for url in urls]
    pages.append(world.warehouse.post(urls[1], data=form_data(world, uuid4().hex, "abc")))
    for page in pages:
        assert page.status_code == 200
        body = page.get_data(as_text=True)
        for forbidden in ("1234.56", "1234,56", "1234", "unit_price", "Preț", "RON", "EUR"):
            assert forbidden not in body, forbidden


def test_purchasing_pages_for_received_goods(world):
    receipt = world.receive({world.l1: "12"}, extras=[receiving.ExtraLine(D("1"), description="Necunoscut")])
    for url in ("/achizitii/in-asteptare", "/achizitii/regularizare", "/achizitii/receptii",
                f"/achizitii/receptii/{receipt}", "/achizitii/stoc", f"/achizitii/comenzi/{world.order}"):
        assert world.purchasing.get(url).status_code == 200, url
    pending = world.lines(receipt)[1].id
    response = world.purchasing.post(
        f"/achizitii/in-asteptare/{pending}", data={"decision": "accept", "reason": "ok"}
    )
    assert response.status_code == 302
    assert world.stock() == {world.p1: D("12")}


@pytest.mark.parametrize("role", ["purchasing", "accounting", "admin"])
def test_other_roles_get_403_on_every_warehouse_route(role, app, make_user, login):
    make_user(role)
    client = login(f"{role}@example.com")
    rules = [rule for rule in app.url_map.iter_rules() if rule.endpoint.startswith("warehouse.")]
    assert len(rules) >= 7
    for rule in rules:
        url = rule.rule
        for name in rule.arguments - set(rule.defaults or {}):
            url = url.replace(f"<int:{name}>", "1")
        for method in rule.methods & {"GET", "POST"}:
            assert client.open(url, method=method).status_code == 403, f"{method} {url}"


def test_order_lines_stay_unchanged_by_receipts(world):
    world.receive({world.l1: "12"})
    with world.app.app_context():
        assert db.session.get(PurchaseOrderLine, world.l1).quantity == D("10")
