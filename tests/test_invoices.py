from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier

import pytest

from app.extensions import db
from app.models import Invoice, InvoiceCancelRequest, User
from app.services import catalog, invoices, orders
from app.services.errors import BusinessError
from app.timeutils import local_today

D = Decimal
TODAY = local_today()


class World:
    def __init__(self, app, make_user, login):
        self.app = app
        self.users = {role: make_user(role) for role in ("accounting", "purchasing", "admin")}
        with app.app_context():
            actor = db.session.get(User, self.users["purchasing"])
            self.supplier = catalog.save_supplier(actor, None, name="Alfa", tax_id="RO1", email="").id
            self.other = catalog.save_supplier(actor, None, name="Beta", tax_id="RO2", email="").id
            self.product = catalog.save_product(actor, None, sku="P1", name="Surub", unit="buc").id
        self.order, (self.line,) = self.new_order(self.supplier)
        self.accounting = login("accounting@example.com")
        self.admin = login("admin@example.com")
        self.purchasing = login("purchasing@example.com")

    def new_order(self, supplier):
        with self.app.app_context():
            order = orders.create_order(
                db.session.get(User, self.users["purchasing"]), supplier_id=supplier,
                order_date=date(2026, 11, 2), expected_date=date(2026, 11, 9), currency="EUR",
                lines=[orders.LineData(self.product, D("10"), D("10.00"))],
            )
            return order.id, [line.id for line in order.lines]

    def form(self, **changes):
        data = {
            "supplier_id": str(self.supplier), "order_id": str(self.order), "number": "FA-001",
            "invoice_date": "2026-11-21", "due_date": "", "currency": "EUR",
            "net_total": "100,00", "vat_total": "21,00", "total": "121,00",
            "order_line_id": [str(self.line)], "description": ["Surub"], "quantity": ["10"],
            "unit_price": ["10"], "vat_rate": ["21"],
        }
        return data | changes

    def create(self, **changes):
        response = self.accounting.post("/contabilitate/facturi/noua", data=self.form(**changes))
        assert response.status_code == 302, response.get_data(as_text=True)
        return int(response.location.rsplit("/", 1)[1])

    def get(self, invoice_id):
        with self.app.app_context():
            invoice = db.session.get(Invoice, invoice_id)
            invoice.lines  # se încarcă înainte de închiderea sesiunii
            return invoice

    def count(self, model=Invoice):
        with self.app.app_context():
            return db.session.execute(db.select(db.func.count()).select_from(model)).scalar_one()

    def set_status(self, invoice_id, status):
        with self.app.app_context():
            db.session.get(Invoice, invoice_id).status = status
            db.session.commit()

    def request_id(self, invoice_id):
        with self.app.app_context():
            return invoices.open_cancel_request(invoice_id).id


@pytest.fixture
def world(app, make_user, login, bnr):
    return World(app, make_user, login)


# --- curs pe factură ----------------------------------------------------------


def test_eur_invoice_dated_on_a_weekend(world, audit_rows):
    invoice = world.get(world.create())
    assert (invoice.exchange_rate, invoice.rate_date) == (D("5.3000"), date(2026, 11, 20))
    assert invoice.total_ron == D("641.30")  # 121.00 x 5.30
    assert invoice.rate_source.endswith("nbrfxrates2026.xml")
    assert invoice.status != "pending_rate"
    assert audit_rows("invoice_created")[0].new_values["total_ron"] == "641.30"

    page = world.accounting.get(f"/contabilitate/facturi/{invoice.id}").get_data(as_text=True)
    assert "5,3000" in page and "641,30" in page


def test_ron_invoice_has_rate_one(world, bnr):
    invoice = world.get(world.create(currency="RON"))
    assert (invoice.exchange_rate, invoice.total_ron, bnr.calls) == (D("1"), D("121.00"), [])


def test_bnr_down_gives_pending_then_retry_solves_it(app, world, bnr, audit_rows):
    bnr.down = True
    invoice_id = world.create()
    invoice = world.get(invoice_id)
    assert (invoice.status, invoice.exchange_rate, invoice.total_ron) == ("pending_rate", None, None)

    runner = app.test_cli_runner()
    assert "Rămase în așteptare: 1" in runner.invoke(args=["retry-rates"]).output
    bnr.down = False
    result = runner.invoke(args=["retry-rates"])
    assert result.exit_code == 0 and "curs adăugat: 1" in result.output
    invoice = world.get(invoice_id)
    assert invoice.total_ron == D("641.30") and invoice.status != "pending_rate"
    entry = audit_rows("invoice_rate_set")[0]
    assert entry.user_id is None and entry.new_values["exchange_rate"] == "5.3000"


# --- calcule și validări ------------------------------------------------------


def test_vat_is_rounded_per_line():
    lines = [invoices.LineData("x", D("1"), D("0.03"), D("19"))] * 3
    # pe linie: 0.0057 -> 0.01 de trei ori; pe total ar fi 0.0171 -> 0.02
    assert invoices.computed_totals(lines) == (D("0.09"), D("0.03"), D("0.12"))


@pytest.mark.parametrize(
    "number", ["FA-001", "fa 001", "Fa/001", "fa.0_01"]
)
def test_numbers_that_count_as_the_same(number):
    assert invoices.normalize_number(number) == "FA001"


def test_duplicate_is_refused_and_audited(world, audit_rows):
    world.create()
    response = world.accounting.post("/contabilitate/facturi/noua", data=world.form(number="fa 001"))
    assert response.status_code == 200
    assert "Există deja o factură" in response.get_data(as_text=True)
    assert world.count() == 1
    entry = audit_rows("invoice_duplicate_refused")[0]
    assert entry.user_id == world.users["accounting"] and entry.new_values["number"] == "fa 001"
    # același număr de la alt furnizor e în regulă
    world.create(supplier_id=str(world.other), order_id="", order_line_id=[""])
    assert world.count() == 2


def test_two_simultaneous_identical_invoices(world):
    barrier = Barrier(2)

    def worker(_):
        with world.app.app_context():
            actor = db.session.get(User, world.users["accounting"])
            data = invoices.InvoiceData(
                world.supplier, None, "X1", date(2026, 11, 20), None, "RON",
                D("1"), D("0"), D("1"), [invoices.LineData("x", D("1"), D("1"), D("0"))],
            )
            barrier.wait()
            try:
                invoices.create_invoice(actor, data)
                return "ok"
            except BusinessError:
                return "refuzată"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(worker, range(2))) == ["ok", "refuzată"]
    assert world.count() == 1


def test_invalid_invoices_are_refused(world):
    foreign_order, (foreign_line,) = world.new_order(world.other)
    _, (other_line,) = world.new_order(world.supplier)
    for changes in (
        {"invoice_date": (TODAY + timedelta(days=1)).isoformat()},
        {"invoice_date": ""},
        {"order_id": str(foreign_order)},
        {"order_line_id": [str(foreign_line)]},
        {"order_line_id": [str(other_line)]},
        {"order_id": ""},  # linie de comandă fără comandă
        {"currency": "USD"},
        {"number": " - "},
        {"quantity": [""], "unit_price": [""]},
        {"vat_rate": ["101"]},
        {"vat_rate": [""]},
        {"total": "-1"},
        {"total": "1,005"},
    ):
        response = world.accounting.post("/contabilitate/facturi/noua", data=world.form(**changes))
        assert response.status_code == 200, changes
    assert world.count() == 0


def test_new_invoice_steps_offer_the_order_lines(world):
    start = world.accounting.get(f"/contabilitate/facturi/noua?supplier_id={world.supplier}")
    assert "fără comandă" in start.get_data(as_text=True)
    form = world.accounting.get(
        f"/contabilitate/facturi/noua?supplier_id={world.supplier}&order_id={world.order}"
    )
    assert f'value="{world.line}" selected' in form.get_data(as_text=True)
    assert world.accounting.get(
        f"/contabilitate/facturi/noua?supplier_id={world.other}&order_id={world.order}"
    ).status_code == 404


# --- editare ------------------------------------------------------------------


def edit(world, invoice_id, **changes):
    return world.accounting.post(f"/contabilitate/facturi/{invoice_id}/editare",
                                 data=world.form(**changes))


def test_edit_keeps_the_rate_unless_date_or_currency_change(world, bnr, audit_rows):
    invoice_id = world.create()
    bnr.down = True  # dacă ar cere din nou cursul, factura ar rămâne fără el
    assert world.accounting.get(f"/contabilitate/facturi/{invoice_id}/editare").status_code == 200
    assert edit(world, invoice_id, total="200", number="FA-002").status_code == 302
    invoice = world.get(invoice_id)
    assert (invoice.number, invoice.exchange_rate, invoice.total_ron) == ("FA-002", D("5.3000"), D("1060.00"))
    entry = audit_rows("invoice_updated")[0]
    assert entry.old_values["total"] == "121.00" and entry.new_values["total"] == "200.00"

    edit(world, invoice_id, invoice_date="2026-11-26")
    assert world.get(invoice_id).exchange_rate == D("5.3200")  # din cache
    edit(world, invoice_id, currency="RON")
    assert world.get(invoice_id).total_ron == D("121.00")
    assert world.count() == 1


def test_edit_cannot_take_an_existing_number(world):
    world.create(number="A1")
    second = world.create(number="A2")
    response = edit(world, second, number="a-1")
    assert response.status_code == 200 and world.get(second).number == "A2"


@pytest.mark.parametrize("status", ["approved", "rejected", "cancelled"])
def test_decided_invoices_cannot_be_edited(world, status):
    invoice_id = world.create()
    world.set_status(invoice_id, status)
    edit(world, invoice_id, number="ALT")
    assert world.get(invoice_id).number == "FA-001"


# --- ștergere prin cerere -----------------------------------------------------


def ask(world, invoice_id, reason="introdusă greșit"):
    return world.accounting.post(f"/contabilitate/facturi/{invoice_id}/cerere-stergere",
                                 data={"reason": reason})


def decide(world, request_id, decision):
    return world.admin.post(f"/admin/cereri-facturi/{request_id}", data={"decision": decision})


def test_delete_request_frees_the_number(world, audit_rows):
    invoice_id = world.create()
    ask(world, invoice_id, " ")
    assert world.count(InvoiceCancelRequest) == 0
    ask(world, invoice_id)
    ask(world, invoice_id)
    assert world.count(InvoiceCancelRequest) == 1

    page = world.admin.get("/admin/cereri-facturi").get_data(as_text=True)
    assert "FA-001" in page and "introdusă greșit" in page and "Alfa" in page
    assert "121" not in page and "641" not in page  # adminul nu vede sume

    decide(world, world.request_id(invoice_id), "approve")
    invoice = world.get(invoice_id)
    assert (invoice.status, invoice.number_key) == ("cancelled", None)
    assert world.count() == 1  # rândul rămâne
    assert "FA-001" not in world.accounting.get("/contabilitate/").get_data(as_text=True)
    assert audit_rows("invoice_cancel_approved")[0].user_id == world.users["admin"]

    world.create()  # același număr poate fi introdus din nou
    assert world.count() == 2


def test_refused_request_keeps_the_invoice(world, audit_rows):
    invoice_id = world.create()
    ask(world, invoice_id)
    request_id = world.request_id(invoice_id)
    decide(world, request_id, "refuse")
    assert world.get(invoice_id).status != "cancelled"
    assert len(audit_rows("invoice_cancel_refused")) == 1
    decide(world, request_id, "approve")  # deja rezolvată
    assert world.get(invoice_id).status != "cancelled"


def test_approved_invoice_cannot_be_deleted(world):
    invoice_id = world.create()
    ask(world, invoice_id)
    request_id = world.request_id(invoice_id)
    world.set_status(invoice_id, "approved")  # aprobată între timp
    decide(world, request_id, "approve")
    assert world.get(invoice_id).status == "approved"

    other = world.create(number="B1")
    world.set_status(other, "approved")
    ask(world, other)
    assert world.count(InvoiceCancelRequest) == 1


# --- legătura cu comenzile și drepturi ----------------------------------------


def test_accounting_sees_only_linked_orders(world):
    other_order, _ = world.new_order(world.supplier)
    assert world.accounting.get(f"/contabilitate/comenzi/{world.order}").status_code == 404
    world.create()
    page = world.accounting.get(f"/contabilitate/comenzi/{world.order}")
    assert page.status_code == 200 and "10,00" in page.get_data(as_text=True)
    assert world.accounting.get(f"/contabilitate/comenzi/{other_order}").status_code == 404


def test_invoiced_order_keeps_its_supplier_and_lines(world):
    world.create()
    with world.app.app_context():
        actor = db.session.get(User, world.users["purchasing"])
        for supplier, line_id, message in (
            (world.other, world.line, "furnizorul"),
            (world.supplier, None, "factură"),
        ):
            with pytest.raises(BusinessError, match=message):
                orders.update_order(
                    actor, world.order, supplier_id=supplier, order_date=date(2026, 11, 2),
                    expected_date=date(2026, 11, 9), currency="EUR",
                    lines=[orders.LineData(world.product, D("10"), D("10"), id=line_id)],
                )
            db.session.rollback()
            actor = db.session.get(User, world.users["purchasing"])


@pytest.mark.parametrize("role", ["purchasing", "warehouse", "admin"])
def test_other_roles_get_403_on_every_accounting_route(role, app, make_user, login):
    make_user(role)
    client = login(f"{role}@example.com")
    rules = [rule for rule in app.url_map.iter_rules() if rule.endpoint.startswith("accounting.")]
    assert len(rules) >= 7
    for rule in rules:
        url = rule.rule
        for name in rule.arguments:
            url = url.replace(f"<int:{name}>", "1")
        for method in rule.methods & {"GET", "POST"}:
            assert client.open(url, method=method).status_code == 403, f"{method} {url}"


def test_only_admin_decides_delete_requests(world):
    invoice_id = world.create()
    ask(world, invoice_id)
    request_id = world.request_id(invoice_id)
    for client in (world.accounting, world.purchasing):
        assert client.get("/admin/cereri-facturi").status_code == 403
        response = client.post(f"/admin/cereri-facturi/{request_id}", data={"decision": "approve"})
        assert response.status_code == 403
    assert world.get(invoice_id).status != "cancelled"
