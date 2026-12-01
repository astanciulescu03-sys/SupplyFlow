"""SECURITY.md, punctul 1: drepturi de acces. Toate cererile trec prin CSRF activ."""

import re
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from app.extensions import db
from app.models import (
    Invoice,
    Product,
    PurchaseOrder,
    Receipt,
    ReceiptLine,
    Supplier,
    User,
)
from app.security import PUBLIC_ENDPOINTS
from app.services import invoices
from app.timeutils import to_local, utcnow

from . import test_invoices, test_receiving

D = Decimal
MISSING = "999999"  # id inexistent, ca matricea de drepturi să nu modifice nimic

ROLES = ("purchasing", "warehouse", "accounting", "admin")
EVERYONE = frozenset(ROLES)
PURCHASING = frozenset({"purchasing"})
WAREHOUSE = frozenset({"warehouse"})
ACCOUNTING = frozenset({"accounting"})
ADMIN = frozenset({"admin"})
PUBLIC = None  # și fără autentificare

# Inventarul rutelor. O rută nouă trebuie trecută aici, altfel testul pică.
ACCESS = {
    "static": PUBLIC,
    "auth.login": PUBLIC,
    "auth.forgot_password": PUBLIC,
    "auth.logout": EVERYONE,
    "main.index": EVERYONE,
    "purchasing.index": PURCHASING,
    "purchasing.overdue": PURCHASING,
    "purchasing.new_order": PURCHASING,
    "purchasing.order_detail": PURCHASING,
    "purchasing.edit_order": PURCHASING,
    "purchasing.change_expected_date": PURCHASING,
    "purchasing.cancel_order": PURCHASING,
    "purchasing.close_line": PURCHASING,
    "purchasing.reopen_line": PURCHASING,
    "purchasing.pending": PURCHASING,
    "purchasing.decide": PURCHASING,
    "purchasing.regularization": PURCHASING,
    "purchasing.receipts": PURCHASING,
    "purchasing.receipt_detail": PURCHASING,
    "purchasing.stock": PURCHASING,
    "purchasing.blocked_invoices": PURCHASING,
    "purchasing.blocked_invoice": PURCHASING,
    "purchasing.suppliers": PURCHASING,
    "purchasing.supplier_form": PURCHASING,
    "purchasing.products": PURCHASING,
    "purchasing.product_form": PURCHASING,
    "warehouse.index": WAREHOUSE,
    "warehouse.new_receipt": WAREHOUSE,
    "warehouse.receipts": WAREHOUSE,
    "warehouse.receipt_detail": WAREHOUSE,
    "warehouse.cancel_receipt": WAREHOUSE,
    "warehouse.stock": WAREHOUSE,
    "warehouse.stock_version": WAREHOUSE,
    "purchasing.stock_version": PURCHASING,
    "purchasing.menu_state": PURCHASING,
    "accounting.invoices_version": ACCOUNTING,
    "accounting.invoice_version": ACCOUNTING,
    "warehouse.consume": WAREHOUSE,
    "warehouse.set_threshold": WAREHOUSE,
    "warehouse.consumptions": WAREHOUSE,
    "warehouse.cancel_consumption": WAREHOUSE,
    "purchasing.consumptions": PURCHASING,
    "accounting.index": ACCOUNTING,
    "accounting.new_invoice": ACCOUNTING,
    "accounting.invoice_totals": ACCOUNTING,
    "accounting.invoice_detail": ACCOUNTING,
    "accounting.edit_invoice": ACCOUNTING,
    "accounting.approve_invoice": ACCOUNTING,
    "accounting.reject_invoice": ACCOUNTING,
    "accounting.request_cancel": ACCOUNTING,
    "accounting.order_detail": ACCOUNTING,
    "accounting.receipt_detail": ACCOUNTING,
    "admin.users_list": ADMIN,
    "admin.create_user": ADMIN,
    "admin.deactivate_user": ADMIN,
    "admin.activate_user": ADMIN,
    "admin.reset_password": ADMIN,
    "admin.invoice_requests": ADMIN,
    "admin.decide_invoice_request": ADMIN,
    "admin.audit_log": ADMIN,
    "admin.change_email": ADMIN,
    "admin.email_notifications": ADMIN,
    "admin.send_notifications": ADMIN,
}


def routes(app):
    """(endpoint, url, metodă) pentru fiecare rută, în afară de fișierele statice."""
    for rule in app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        url = re.sub(r"<int:\w+>", MISSING, rule.rule)
        for method in sorted(rule.methods & {"GET", "POST"}):
            yield rule.endpoint, url, method


def csrf_token(client):
    """Tokenul din pagina curentă: formularul de delogare sau cel de login."""
    response = client.get("/login", follow_redirects=True)
    return re.search(r'name="csrf_token"[^>]*value="([^"]+)"', response.get_data(as_text=True)).group(1)


def post(client, url, data=None, **kwargs):
    return client.post(url, data=(data or {}) | {"csrf_token": csrf_token(client)}, **kwargs)


def sent_to_login(response):
    return response.status_code == 302 and response.location.startswith("/login")


def fetch(app, model, item_id, *load):
    with app.app_context():
        item = db.session.get(model, item_id)
        for name in load:
            getattr(item, name)
        return item


def count(app, model):
    with app.app_context():
        return db.session.execute(db.select(db.func.count()).select_from(model)).scalar_one()


@pytest.fixture
def csrf(app):
    """Pornește CSRF după ce fixturile și-au autentificat clienții."""

    def enable():
        app.config["WTF_CSRF_ENABLED"] = True

    return enable


# --- inventar și protecție implicită ------------------------------------------


def test_every_route_is_in_the_inventory(app):
    assert {rule.endpoint for rule in app.url_map.iter_rules()} == set(ACCESS)
    assert {endpoint for endpoint, roles in ACCESS.items() if roles is PUBLIC} == PUBLIC_ENDPOINTS


def test_a_route_without_decorator_still_requires_login(app, make_user, login):
    app.add_url_rule("/uitata", "forgotten", lambda: "secret", methods=["GET", "POST"])
    anonymous = app.test_client()
    app.config["WTF_CSRF_ENABLED"] = True
    for response in (anonymous.get("/uitata"), post(anonymous, "/uitata")):
        assert sent_to_login(response)
        assert "secret" not in response.get_data(as_text=True)


def test_unknown_address_and_static_files(app):
    client = app.test_client()
    assert client.get("/nu-exista").status_code == 404
    response = client.get("/static/style.css")
    assert response.status_code == 200
    response.close()


# --- fiecare rută pentru fiecare rol ------------------------------------------


@pytest.mark.parametrize("role", ROLES)
def test_route_matrix_for_role(role, app, make_user, login, csrf):
    make_user(role)
    client = login(f"{role}@example.com")
    csrf()
    token = csrf_token(client)
    # Delogarea la urmă, ca restul cererilor să rămână autentificate.
    for endpoint, url, method in sorted(routes(app), key=lambda item: item[0] == "auth.logout"):
        data = {"csrf_token": token} if method == "POST" else None
        response = client.open(url, method=method, data=data)
        where = f"{role}: {method} {url}"
        assert "Formularul a expirat" not in response.get_data(as_text=True), where
        allowed = ACCESS[endpoint]
        if allowed is PUBLIC or role in allowed:
            assert response.status_code != 403 and response.status_code < 500, where
            assert endpoint == "auth.logout" or not sent_to_login(response), where
        else:
            assert response.status_code == 403, where


def test_route_matrix_anonymous(app, csrf):
    client = app.test_client()
    csrf()
    token = csrf_token(client)
    for endpoint, url, method in routes(app):
        data = {"csrf_token": token} if method == "POST" else None
        response = client.open(url, method=method, data=data)
        where = f"anonim: {method} {url}"
        assert "Formularul a expirat" not in response.get_data(as_text=True), where
        if ACCESS[endpoint] is PUBLIC:
            assert response.status_code == 200, where
        else:
            assert sent_to_login(response), where


# --- ID-uri schimbate și legături între obiecte -------------------------------


@pytest.fixture
def billing(app, make_user, login, bnr):
    return test_invoices.World(app, make_user, login)


@pytest.fixture
def goods(app, make_user, login):
    return test_receiving.World(app, make_user, login)


def test_invoice_edit_refuses_foreign_order_and_lines(app, billing, csrf):
    invoice_id = billing.create()
    foreign_order, (foreign_line,) = billing.new_order(billing.other)
    _, (other_line,) = billing.new_order(billing.supplier)
    csrf()
    url = f"/contabilitate/facturi/{invoice_id}/editare"
    for changes in (
        {"order_id": str(foreign_order), "order_line_id": [str(foreign_line)]},
        {"order_line_id": [str(foreign_line)]},
        {"order_line_id": [str(other_line)]},
        {"supplier_id": str(billing.other)},  # comanda rămâne a primului furnizor
    ):
        assert post(billing.accounting, url, billing.form(**changes)).status_code == 200, changes
    invoice = billing.get(invoice_id)
    assert (invoice.supplier_id, invoice.order_id) == (billing.supplier, billing.order)
    assert [line.order_line_id for line in invoice.lines] == [billing.line]


def test_accounting_reads_only_documents_linked_to_invoices(app, billing, make_user, login):
    make_user("warehouse")
    warehouse = login("warehouse@example.com")
    free_order, (free_line,) = billing.new_order(billing.supplier)
    received = (to_local(utcnow()) - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M")
    receipts = []
    for order_id, line_id in ((billing.order, billing.line), (free_order, free_line)):
        response = warehouse.post(
            f"/depozit/comenzi/{order_id}/receptie",
            data={"token": uuid4().hex, "received_at": received, f"qty_{line_id}": "1"},
        )
        receipts.append(int(response.location.rsplit("/", 1)[1]))
    billing.create()

    client = billing.accounting
    assert client.get(f"/contabilitate/receptii/{receipts[0]}").status_code == 200
    assert client.get(f"/contabilitate/receptii/{receipts[1]}").status_code == 404
    assert client.get(f"/contabilitate/comenzi/{free_order}").status_code == 404


def test_receipt_form_ignores_foreign_fields(app, goods, csrf):
    other_order, (foreign,) = goods.new_order(("1", goods.p1))
    with app.app_context():
        other_supplier = Supplier(name="Beta", tax_id="RO2")
        db.session.add(other_supplier)
        db.session.commit()
        other_supplier = other_supplier.id
    csrf()
    url = f"/depozit/comenzi/{goods.order}/receptie"
    base = test_receiving.form_data(goods, uuid4().hex, "")

    # Doar o linie străină: nu rămâne nimic de salvat.
    assert post(goods.warehouse, url, base | {f"qty_{foreign}": "1"}).status_code == 200
    assert count(app, Receipt) == 0

    response = post(goods.warehouse, url, base | {
        f"qty_{goods.l1}": "2", f"qty_{foreign}": "1",
        "order_id": str(other_order), "supplier_id": str(other_supplier),
    })
    assert response.status_code == 302
    receipt_id = int(response.location.rsplit("/", 1)[1])
    receipt = fetch(app, Receipt, receipt_id)
    assert (receipt.order_id, receipt.supplier_id) == (goods.order, goods.supplier)
    assert goods.summary(receipt_id) == [(goods.l1, D("2"), "accepted")]
    assert goods.accepted(foreign) == [0]


def test_missing_objects_give_no_server_error(app, goods, csrf):
    csrf()
    assert goods.warehouse.get(f"/depozit/receptii/{MISSING}").status_code == 404
    assert post(goods.warehouse, f"/depozit/receptii/{MISSING}/anulare", {"reason": "x"}).status_code == 404
    assert post(goods.purchasing, f"/achizitii/linii/{MISSING}/inchide", {"reason": "x"}).status_code == 404
    response = post(goods.purchasing, f"/achizitii/in-asteptare/{MISSING}",
                    {"decision": "accept", "reason": "x"})
    assert response.status_code == 404
    response = post(goods.purchasing, "/achizitii/regularizare",
                    {"line_id": [MISSING], f"price_{MISSING}": "1", "currency": "RON"})
    assert response.status_code == 200


# --- câmpuri sensibile adăugate în cerere -------------------------------------

FORGED_INVOICE = {
    "status": "approved", "approved_by_id": "1", "approved_at": "2026-11-21T10:00",
    "exchange_rate": "1.0000", "rate_date": "2020-01-01", "rate_source": "inventat",
    "total_ron": "0.01", "number_key": "", "created_by_id": "999999", "decision_reason": "forțat",
    "can_override": "1",
}


def _check_untouched_by_forgery(billing, invoice):
    assert invoice.status in ("blocked", "ready")
    assert (invoice.approved_by_id, invoice.approved_at, invoice.decision_reason) == (None, None, None)
    assert (invoice.exchange_rate, invoice.rate_date) == (D("5.3000"), date(2026, 11, 20))
    assert invoice.rate_source.endswith("nbrfxrates2026.xml")
    assert invoice.total_ron == D("641.30")
    assert invoice.number_key is not None
    assert invoice.created_by_id == billing.users["accounting"]


def test_extra_parameters_cannot_set_invoice_fields(app, billing, csrf):
    csrf()
    response = post(billing.accounting, "/contabilitate/facturi/noua", billing.form() | FORGED_INVOICE)
    assert response.status_code == 302
    invoice_id = int(response.location.rsplit("/", 1)[1])
    _check_untouched_by_forgery(billing, billing.get(invoice_id))

    response = post(billing.accounting, f"/contabilitate/facturi/{invoice_id}/editare",
                    billing.form() | FORGED_INVOICE)
    assert response.status_code == 302
    _check_untouched_by_forgery(billing, billing.get(invoice_id))


def test_extra_parameters_cannot_force_an_approval(app, billing, csrf):
    invoice_id = billing.create()  # nimic recepționat: cantitatea blochează, fără excepție
    csrf()
    post(billing.accounting, f"/contabilitate/facturi/{invoice_id}/aprobare",
         {"reason": "vreau", "status": "approved", "can_override": "1", "force": "1"})
    invoice = fetch(app, Invoice, invoice_id)
    assert (invoice.status, invoice.approved_by_id) == ("blocked", None)


def test_extra_parameters_cannot_set_order_or_receipt_fields(app, goods, csrf):
    csrf()
    forged = {"status": "cancelled", "number": "PO-1999-0001", "created_by_id": MISSING,
              "cancel_reason": "forțat"}
    response = post(goods.purchasing, "/achizitii/comenzi/noua", forged | {
        "supplier_id": str(goods.supplier), "order_date": "2026-11-02", "expected_date": "2026-11-09",
        "currency": "RON", "line_id": [""], "product_id": [str(goods.p1)],
        "quantity": ["1"], "unit_price": ["1"],
    })
    assert response.status_code == 302
    order = fetch(app, PurchaseOrder, int(response.location.rsplit("/", 1)[1]))
    assert (order.status, order.cancel_reason) == ("open", None)
    assert order.number != forged["number"] and order.created_by_id == goods.users["purchasing"]

    data = test_receiving.form_data(goods, uuid4().hex, "12") | {
        "status": "accepted", "created_by_id": MISSING, "cancelled_at": "2026-11-21T10:00",
    }
    response = post(goods.warehouse, f"/depozit/comenzi/{goods.order}/receptie", data)
    receipt_id = int(response.location.rsplit("/", 1)[1])
    receipt = fetch(app, Receipt, receipt_id)
    assert receipt.cancelled_at is None and receipt.created_by_id == goods.users["warehouse"]
    # Surplusul rămâne în așteptare, orice stare ar cere formularul.
    assert [line.status for line in goods.lines(receipt_id)] == ["accepted", "pending"]
    assert count(app, ReceiptLine) == 2


def test_extra_parameters_cannot_set_account_or_catalog_fields(app, make_user, login, csrf):
    admin_id = make_user("admin")
    make_user("purchasing")
    admin = login("admin@example.com")
    purchasing = login("purchasing@example.com")
    csrf()

    post(admin, "/admin/utilizatori/nou", {
        "name": "Ion", "email": "ion@example.com", "role": "accounting", "password": "abcde",
        "id": MISSING, "active": "0", "session_version": "99", "password_hash": "x",
    })
    with app.app_context():
        user = db.session.execute(db.select(User).where(User.email == "ion@example.com")).scalar_one()
        assert (user.role, user.active, user.session_version) == ("accounting", True, 1)
        assert str(user.id) != MISSING and user.password_hash != "x"
        user_id = user.id

    post(admin, f"/admin/utilizatori/{user_id}/parola", {
        "password": "noua1", "confirm": "noua1", "role": "admin", "email": "alt@example.com",
        "user_id": str(admin_id),
    })
    user = fetch(app, User, user_id)
    assert (user.role, user.email) == ("accounting", "ion@example.com")
    assert fetch(app, User, admin_id).session_version == 1

    post(purchasing, "/achizitii/produse/nou",
         {"sku": "Z1", "name": "Zar", "unit": "buc", "id": MISSING})
    assert count(app, Product) == 1
    assert fetch(app, Product, int(MISSING)) is None


# --- Depozitul nu primește prețuri --------------------------------------------

PRICE_TRACES = ("1234", "7777", "unit_price", "total_ron", "Preț", "RON", "EUR")


def _no_prices(response, where):
    # Tokenul CSRF e aleator și ar putea conține întâmplător unul dintre șiruri.
    body = re.sub(r'name="csrf_token"[^>]*value="[^"]+"', "", response.get_data(as_text=True))
    for trace in PRICE_TRACES:
        assert trace not in body, f"{where}: {trace}"


def test_no_warehouse_response_contains_prices(app, goods, make_user, csrf):
    accounting = make_user("accounting")
    received = goods.receive({goods.l1: "4"})
    spare = goods.receive({goods.l2: "1"}, extras=[
        test_receiving.receiving.ExtraLine(D("1"), product_id=goods.p2)
    ])
    with app.app_context():  # factură aprobată: anularea recepției va fi refuzată cu mesaj
        actor = db.session.get(User, accounting)
        invoice = invoices.create_invoice(actor, invoices.InvoiceData(
            goods.supplier, goods.order, "F-1", test_receiving.TODAY, None, "RON",
            D("4938.24"), D("0"), D("4938.24"),
            [invoices.LineData("Surub", D("4"), D("1234.56"), D("0"), order_line_id=goods.l1)],
        ))
        invoice_id = invoice.id
        invoices.approve(actor, invoice_id)
    csrf()
    client = goods.warehouse

    # Toate paginile GET ale Depozitului, cu obiecte reale.
    ids = {"order_id": goods.order, "receipt_id": received}
    checked = 0
    for rule in app.url_map.iter_rules():
        if rule.endpoint.startswith("warehouse.") and "GET" in rule.methods:
            url = re.sub(r"<int:(\w+)>", lambda match: str(ids[match.group(1)]), rule.rule)
            response = client.get(url)
            assert response.status_code == 200, url
            _no_prices(response, url)
            checked += 1
    assert checked >= 6

    # Răspunsurile de după trimiterea formularelor, cu mesajele de succes și de eroare.
    order_url = f"/depozit/comenzi/{goods.order}/receptie"
    for where, url, data, expected in (
        ("anulare refuzată", f"/depozit/receptii/{received}/anulare", {"reason": "x"}, "factură aprobată"),
        ("anulare reușită", f"/depozit/receptii/{spare}/anulare", {"reason": "x"}, "fost anulată"),
        ("recepție salvată", order_url,
         test_receiving.form_data(goods, uuid4().hex, "1"), "fost înregistrată"),
        ("recepție invalidă", order_url,
         test_receiving.form_data(goods, uuid4().hex, "abc"), "alert-danger"),
        ("fără comandă, invalidă", "/depozit/receptii/noua", {}, "alert-danger"),
    ):
        response = post(client, url, data, follow_redirects=True)
        assert expected in response.get_data(as_text=True), where
        _no_prices(response, where)

    # Paginile altor roluri și cele de eroare.
    for url in (f"/achizitii/comenzi/{goods.order}", f"/contabilitate/facturi/{invoice_id}",
                f"/contabilitate/comenzi/{goods.order}"):
        response = client.get(url)
        assert response.status_code == 403, url
        _no_prices(response, url)
    _no_prices(client.get(f"/depozit/receptii/{MISSING}"), "404")


# --- dezactivare și schimbare de rol ------------------------------------------


def _change_user(app, user_id, **changes):
    with app.app_context():
        user = db.session.get(User, user_id)
        for name, value in changes.items():
            setattr(user, name, value)
        db.session.commit()


def test_role_change_applies_on_the_next_request(app, make_user, login, csrf):
    user_id = make_user("purchasing")
    client = login("purchasing@example.com")
    csrf()
    assert client.get("/achizitii/").status_code == 200

    _change_user(app, user_id, role="warehouse")  # aplicația nu are editare de rol
    assert client.get("/achizitii/").status_code == 403
    response = post(client, "/achizitii/furnizori/nou", {"name": "Gama", "tax_id": "RO3"})
    assert response.status_code == 403 and count(app, Supplier) == 0
    assert client.get("/depozit/").status_code == 200


def test_deactivated_user_cannot_even_post(app, make_user, login, csrf):
    user_id = make_user("purchasing")
    client = login("purchasing@example.com")
    csrf()
    token = csrf_token(client)

    _change_user(app, user_id, active=False)
    response = client.post("/achizitii/furnizori/nou",
                           data={"csrf_token": token, "name": "Gama", "tax_id": "RO3"})
    assert sent_to_login(response)
    assert count(app, Supplier) == 0
