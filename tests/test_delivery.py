"""Verificări pe toată aplicația și datele demo."""

import re

import pytest

from app.extensions import db
from app.models import Invoice, PurchaseOrder, User
from app.services import notifications, orders, receiving

PUBLIC = {"static", "auth.login", "auth.forgot_password"}


def routes(app):
    for rule in app.url_map.iter_rules():
        url = re.sub(r"<int:\w+>", "1", rule.rule)
        if rule.endpoint != "static":
            yield rule.endpoint, url, rule.methods & {"GET", "POST"}


def test_every_page_requires_login(app, client):
    checked = 0
    for endpoint, url, methods in routes(app):
        if endpoint in PUBLIC:
            continue
        for method in methods:
            response = client.open(url, method=method)
            assert response.status_code == 302, f"{method} {url}"
            assert response.location.startswith("/login"), url
            checked += 1
    assert checked > 50


def test_every_post_requires_a_csrf_token(app, client):
    app.config["WTF_CSRF_ENABLED"] = True
    posts = [url for _, url, methods in routes(app) if "POST" in methods]
    assert len(posts) > 20
    for url in posts:
        assert client.post(url).status_code == 400, url


def test_internal_errors_are_not_shown(app, make_user, login, monkeypatch):
    make_user("warehouse")
    page_client = login("warehouse@example.com")

    def fail(*args, **kwargs):
        raise RuntimeError("detaliu-intern")

    monkeypatch.setattr(receiving, "warehouse_orders", fail)
    app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=False)
    response = page_client.get("/depozit/")
    body = response.get_data(as_text=True)
    assert response.status_code == 500
    assert "detaliu-intern" not in body and "Traceback" not in body


def seed(app, password="demo123"):
    return app.test_cli_runner().invoke(args=["seed-demo"], input=f"{password}\n{password}\n")


def test_seed_demo_shows_every_problem(app, bnr, login):
    result = seed(app)
    assert result.exit_code == 0, result.output
    assert "demo123" not in result.output
    for email in ("admin@demo.ro", "achizitii@demo.ro", "depozit@demo.ro", "contabil@demo.ro"):
        login(email, "demo123")

    with app.app_context():
        assert orders.overdue_lines()
        assert len(receiving.pending_lines()) == 2  # surplus și necomandat
        statuses = dict(db.session.execute(db.select(Invoice.number, Invoice.status)).all())
        assert statuses["ALF-2001"] == "blocked" and statuses["ALF-2002"] == "ready"
        assert statuses["EP-88"] in ("blocked", "pending_rate")  # depinde de datele din fișiere
        assert "partially_received" in db.session.execute(db.select(PurchaseOrder.status)).scalars().all()
        sections = notifications.sections_by_role(orders.local_today())
        assert len(sections["purchasing"]) == 3


def test_seed_demo_refuses_a_database_with_data(app, bnr):
    assert seed(app).exit_code == 0
    result = seed(app)
    assert result.exit_code != 0 and "bază goală" in result.output
    with app.app_context():
        assert db.session.execute(db.select(db.func.count(User.id))).scalar_one() == 4
