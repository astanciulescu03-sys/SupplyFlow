"""Pragul de avertizare pus de Depozit și emailul imediat către Achiziții."""

from decimal import Decimal
from uuid import uuid4

import pytest

from app.extensions import db
from app.models import Product, User
from app.services import mail, notifications, orders, receiving, stock

from . import test_receiving

D = Decimal


@pytest.fixture
def world(app, make_user, login):
    world = test_receiving.World(app, make_user, login)
    make_user("purchasing", email="nebifat@example.com")
    with app.app_context():
        for user_id in world.users.values():  # și Depozitul: rolul trebuie să-l excludă
            db.session.get(User, user_id).email_notifications = True
        db.session.commit()
    world.receive({world.l1: "10", world.l2: "5"})  # comanda e primită: nimic în așteptare
    return world


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(mail, "send", lambda to, subject, body: sent.append((to, subject, body)))
    return sent


def set_threshold(world, value, product=None):
    url = f"/depozit/produse/{product or world.p1}/prag"
    return world.warehouse.post(url, data={"threshold": value}, follow_redirects=True)


def consume(world, quantity):
    world.run(stock.consume, token=uuid4().hex, product_id=world.p1, quantity=D(quantity), reason="montaj")


def threshold(world):
    with world.app.app_context():
        return db.session.get(Product, world.p1).min_stock


def summary(world):
    with world.app.app_context():
        sections = notifications.sections_by_role(orders.local_today())["purchasing"]
    return [row for title, rows, _ in sections if title == "Produse cu stoc la limită" for row in rows]


def test_warehouse_sets_and_clears_the_threshold(world, audit_rows, outbox):
    page = set_threshold(world, "4,5").get_data(as_text=True)
    assert "Pragul a fost salvat" in page and 'value="4,5"' in page and "peste prag" in page
    assert "1234" not in page
    assert threshold(world) == D("4.5")
    for bad in ("abc", "-1", "1,0005", "NaN"):
        assert "Pragul trebuie" in set_threshold(world, bad).get_data(as_text=True), bad
    assert threshold(world) == D("4.5")
    set_threshold(world, "")
    assert threshold(world) is None
    assert [entry.new_values for entry in audit_rows("stock_threshold_set")] == [
        {"min_stock": "4.500"}, {"min_stock": None}
    ]
    assert outbox == []
    # Achizițiile doar citesc.
    assert world.purchasing.post(f"/depozit/produse/{world.p1}/prag", data={"threshold": "9"}).status_code == 403
    assert "/prag" not in world.purchasing.get("/achizitii/stoc").get_data(as_text=True)


def test_one_email_when_stock_reaches_the_threshold(world, outbox, audit_rows):
    set_threshold(world, "6")
    consume(world, "3")  # 7, încă peste
    assert outbox == [] and summary(world) == []
    consume(world, "1")  # exact 6
    [(to, subject, body)] = outbox
    assert to == "purchasing@example.com" and "stoc la limită" in subject
    assert "stoc 6 buc, prag 6 buc" in body and "1234" not in body
    consume(world, "2")  # deja sub prag: fără alt email imediat
    assert len(outbox) == 1
    assert summary(world) == ["P1 - Surub: stoc 4 buc, prag 6 buc, nimic comandat"]
    assert len(audit_rows("stock_alert_sent")) == 1
    page = world.purchasing.get("/achizitii/stoc").get_data(as_text=True)
    assert ">de comandat<" in page and "la limită" in page


def test_setting_a_threshold_already_reached_sends_at_once(world, outbox):
    set_threshold(world, "10")
    assert len(outbox) == 1
    set_threshold(world, "12")  # era deja la limită
    assert len(outbox) == 1


def test_without_a_threshold_the_alert_is_at_zero(world, outbox):
    consume(world, "9")
    assert outbox == []
    consume(world, "1")
    assert len(outbox) == 1 and "stoc 0 buc" in outbox[0][2] and "prag" not in outbox[0][2]


def test_no_immediate_email_when_already_ordered(world, outbox):
    set_threshold(world, "6")
    world.new_order(("20", world.p1))
    consume(world, "5")
    assert outbox == [] and summary(world) == []
    page = world.purchasing.get("/achizitii/stoc").get_data(as_text=True)
    assert "comandat, în așteptare: 20" in page


def test_cancelling_a_receipt_can_reach_the_threshold(world, outbox):
    set_threshold(world, "10")
    outbox.clear()
    set_threshold(world, "11")
    extra = world.receive(order=False, extras=[receiving.ExtraLine(D("5"), product_id=world.p1)])
    world.decide(world.lines(extra)[0].id)  # 15, peste prag
    assert outbox == []
    world.run(receiving.cancel_receipt, extra, "greșită")  # înapoi la 10
    assert len(outbox) == 1


def test_a_mail_error_does_not_lose_the_consumption(world, monkeypatch, audit_rows):
    def fail(*args):
        raise OSError("server indisponibil")

    monkeypatch.setattr(mail, "send", fail)
    consume(world, "10")
    assert world.stock()[world.p1] == D("0")
    assert len(audit_rows("stock_alert_failed")) == 1
