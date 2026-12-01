"""Consum din stoc, protecția recepțiilor și alerta de stoc la limită."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import pytest

from app.extensions import db
from app.models import Consumption, StockMovement, User
from app.services import notifications, orders, receiving, stock
from app.services.errors import BusinessError

from . import test_receiving

D = Decimal


@pytest.fixture
def world(app, make_user, login):
    return test_receiving.World(app, make_user, login)


def consume(world, quantity, product=None, **kwargs):
    data = {"token": uuid4().hex, "product_id": product or world.p1,
            "quantity": D(quantity), "reason": "producție"} | kwargs
    with world.app.app_context():
        actor = db.session.get(User, world.users["warehouse"])
        consumption, _ = stock.consume(actor, **data)
        return consumption.id


def cancel(world, receipt_id):
    world.run(receiving.cancel_receipt, receipt_id, "greșită")


def undo(world, consumption_id):
    world.run(stock.cancel_consumption, consumption_id, "greșit")


def test_consumption_lowers_stock_and_can_be_cancelled(world, audit_rows):
    world.receive({world.l1: "10"})
    first = consume(world, "4")
    assert world.stock() == {world.p1: D("6")}
    for quantity in ("7", "0", "-1"):
        with pytest.raises(BusinessError):
            consume(world, quantity)
    with pytest.raises(BusinessError):
        consume(world, "1", reason=" ")
    with pytest.raises(BusinessError):
        consume(world, "1", product=world.p2)  # nu a intrat niciodată
    assert world.stock() == {world.p1: D("6")} and world.count(Consumption) == 1

    undo(world, first)
    assert world.stock() == {world.p1: D("10")}
    with pytest.raises(BusinessError):
        undo(world, first)
    assert world.count(Consumption) == 1 and world.count(StockMovement) == 3  # nimic șters
    assert audit_rows("stock_consumed")[0].new_values["quantity"] == "4.000"
    assert audit_rows("consumption_cancelled")[0].new_values == {"reason": "greșit"}


def test_receipt_with_consumed_goods_cannot_be_cancelled(world):
    """Primul intrat, primul ieșit: consumul ia din recepția cea mai veche."""
    first = world.receive({world.l1: "6"})
    second = world.receive({world.l1: "4"})
    used = consume(world, "2")
    with pytest.raises(BusinessError, match="consumat"):
        cancel(world, first)
    assert world.stock() == {world.p1: D("8")} and world.status() == "partially_received"
    cancel(world, second)  # din ea nu s-a luat nimic
    assert world.stock() == {world.p1: D("4")}
    with pytest.raises(BusinessError):
        cancel(world, first)
    undo(world, used)
    cancel(world, first)
    assert world.stock() == {world.p1: D("0")}


def test_goods_received_after_a_consumption_are_untouched(world):
    first = world.receive({world.l1: "5"})
    consume(world, "5")
    second = world.receive({world.l1: "5"})
    cancel(world, second)
    with pytest.raises(BusinessError):
        cancel(world, first)


def test_two_simultaneous_consumptions_never_go_below_zero(world):
    world.receive({world.l1: "10"})
    barrier = Barrier(2)

    def worker(_):
        barrier.wait()
        try:
            consume(world, "7")
            return "ok"
        except BusinessError:
            return "refuzat"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(worker, range(2))) == ["ok", "refuzat"]
    assert world.stock() == {world.p1: D("3")}


def test_warehouse_pages_and_double_submit(world, make_user):
    world.receive({world.l1: "10"})
    page = world.warehouse.get("/depozit/stoc").get_data(as_text=True)
    assert "Consum din stoc" in page and "de comandat" not in page
    data = {"token": uuid4().hex, "product_id": str(world.p1), "quantity": "2,5", "reason": "montaj"}
    assert world.warehouse.post("/depozit/consum", data=data).status_code == 302
    assert world.warehouse.post("/depozit/consum", data=data).status_code == 302
    assert world.stock() == {world.p1: D("7.5")}
    response = world.warehouse.post("/depozit/consum", data=data | {"token": uuid4().hex, "quantity": "100"})
    assert "Stoc insuficient" in response.get_data(as_text=True)

    history = world.warehouse.get("/depozit/consumuri").get_data(as_text=True)
    assert "montaj" in history and "Anulează" in history
    for body in (page, history, response.get_data(as_text=True)):
        assert "1234" not in body
    # Achizițiile doar citesc.
    body = world.purchasing.get("/achizitii/consumuri").get_data(as_text=True)
    assert "montaj" in body and "Anulează" not in body
    assert "Consum din stoc" not in world.purchasing.get("/achizitii/stoc").get_data(as_text=True)
    assert world.purchasing.post("/depozit/consum", data=data).status_code == 403


def test_zero_stock_alert_for_purchasing(world):
    def state():
        page = world.purchasing.get("/achizitii/stoc").get_data(as_text=True)
        with world.app.app_context():
            sections = notifications.sections_by_role(orders.local_today())["purchasing"]
        emailed = any(title == "Produse cu stoc la limită" for title, _, _ in sections)
        blinking = 'title="Există produse cu stoc la limită, necomandate"' in page
        assert blinking == emailed
        return blinking, page

    world.receive({world.l1: "10", world.l2: "5"})
    assert not state()[0]
    consume(world, "10")  # comanda e primită integral, deci nimic în așteptare
    blinking, page = state()
    assert blinking and ">de comandat<" in page
    assert "de comandat" not in world.warehouse.get("/depozit/stoc").get_data(as_text=True)

    world.new_order(("20", world.p1))
    blinking, page = state()
    assert not blinking and "comandat, în așteptare: 20" in page and ">de comandat<" not in page
