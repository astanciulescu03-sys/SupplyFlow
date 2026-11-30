"""Scenariile obligatorii din PLAN.md, Pasul 6."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier
from time import sleep
from uuid import uuid4

import pytest

from app.extensions import db
from app.models import Invoice, User
from app.services import catalog, invoices, matching, orders, receiving
from app.services.errors import BusinessError
from app.timeutils import utcnow

D = Decimal
DAY = date(2026, 11, 20)


class World:
    """Comandă în RON: 10 bucăți la 10,00."""

    def __init__(self, app, make_user, login):
        self.app = app
        self.users = {role: make_user(role) for role in ("accounting", "purchasing", "warehouse")}
        with app.app_context():
            actor = self.actor("purchasing")
            self.supplier = catalog.save_supplier(actor, None, name="Alfa", tax_id="RO1", email="").id
            self.product = catalog.save_product(actor, None, sku="P1", name="Surub", unit="buc").id
            order = orders.create_order(
                actor, supplier_id=self.supplier, order_date=date(2026, 11, 2),
                expected_date=date(2026, 11, 9), currency="RON",
                lines=[orders.LineData(self.product, D("10"), D("10.00"))],
            )
            self.order, self.line = order.id, order.lines[0].id
        self.accounting = login("accounting@example.com")
        self.login = login
        self.number = 0

    def actor(self, role):
        return db.session.get(User, self.users[role])

    def receive(self, quantity):
        with self.app.app_context():
            receipt, _ = receiving.create_receipt(
                self.actor("warehouse"), token=uuid4().hex, order_id=self.order,
                received_at=utcnow() - timedelta(minutes=1),
                order_quantities={self.line: D(quantity)},
            )
            return receipt.id

    def run(self, function, *args, role="accounting", **kwargs):
        with self.app.app_context():
            return function(self.actor(role), *args, **kwargs)

    def data(self, *lines, **changes):
        """lines: (cantitate, preț, linie de comandă). TVA 0, totaluri corecte implicit."""
        lines = lines or (("10", "10.00", self.line),)
        items = [
            invoices.LineData("Surub", D(q), D(p), D("0"), order_line_id=line) for q, p, line in lines
        ]
        total = sum((invoices.line_amounts(item)[0] for item in items), D("0"))
        self.number += 1
        values = dict(
            supplier_id=self.supplier, order_id=self.order, number=f"F{self.number}",
            invoice_date=DAY, due_date=None, currency="RON",
            net_total=total, vat_total=D("0"), total=total, lines=items,
        )
        return invoices.InvoiceData(**(values | changes))

    def invoice(self, *lines, **changes):
        data = self.data(*lines, **changes)
        with self.app.app_context():
            return invoices.create_invoice(self.actor("accounting"), data).id

    def status(self, invoice_id):
        with self.app.app_context():
            return db.session.get(Invoice, invoice_id).status

    def issues(self, invoice_id):
        with self.app.app_context():
            return sorted({issue.type for issue in matching.active_issues(invoice_id)})

    def approve(self, invoice_id, reason=None):
        self.run(invoices.approve, invoice_id, reason)

    def post_approve(self, invoice_id, reason=""):
        return self.accounting.post(f"/contabilitate/facturi/{invoice_id}/aprobare", data={"reason": reason})


@pytest.fixture
def world(app, make_user, login, bnr):
    return World(app, make_user, login)


def test_everything_matches(world, audit_rows):
    world.receive("10")
    invoice = world.invoice()
    assert (world.status(invoice), world.issues(invoice)) == ("ready", [])
    world.approve(invoice)
    assert world.status(invoice) == "approved"
    entry = audit_rows("invoice_approved")[0]
    assert entry.new_values["exception"] is False


def test_partial_goods_block_until_the_second_delivery(world):
    world.receive("4")
    invoice = world.invoice()
    assert (world.status(invoice), world.issues(invoice)) == ("blocked", ["quantity"])
    world.receive("6")
    assert (world.status(invoice), world.issues(invoice)) == ("ready", [])


def test_two_invoices_for_the_same_goods(world):
    world.receive("10")
    first, second = world.invoice(), world.invoice()
    assert [world.status(first), world.status(second)] == ["ready", "blocked"]
    world.approve(first)
    assert world.status(second) == "blocked"
    with pytest.raises(BusinessError):
        world.approve(second, "vreau")


def test_repeated_lines_are_added_together(world):
    world.receive("10")
    invoice = world.invoice(("6", "10.00", world.line), ("6", "10.00", world.line))
    assert (world.status(invoice), world.issues(invoice)) == ("blocked", ["quantity"])


def test_pending_surplus_cannot_be_paid(world):
    receipt = world.receive("13")
    invoice = world.invoice(("13", "10.00", world.line))
    assert (world.status(invoice), world.issues(invoice)) == ("blocked", ["quantity"])
    with world.app.app_context():
        pending = next(line.id for line in db.session.get(receiving.Receipt, receipt).lines if line.status == "pending")
    world.run(receiving.decide_line, pending, role="purchasing", accept=True, reason="păstrăm")
    assert world.status(invoice) == "ready"


@pytest.mark.parametrize(
    "lines, changes, issue",
    [
        ((("10", "10.01", True),), {}, "price"),
        ((("10", "9.99", True),), {}, "price"),
        ((("10", "10.00", True),), {"currency": "EUR"}, "currency"),
        ((("10", "10.00", True),), {"total": D("100.02")}, "totals"),
    ],
)
def test_overridable_problems_need_a_reason(world, audit_rows, lines, changes, issue):
    world.receive("10")
    lines = [(q, p, world.line) for q, p, _ in lines]
    invoice = world.invoice(*lines, **changes)
    assert (world.status(invoice), world.issues(invoice)) == ("blocked", [issue])

    world.post_approve(invoice, "")
    assert world.status(invoice) == "blocked"
    world.post_approve(invoice, "confirmat de furnizor")
    assert world.status(invoice) == "approved"
    entry = audit_rows("invoice_approved")[0]
    assert entry.new_values["exception"] and entry.new_values["reason"] == "confirmat de furnizor"
    # factura aprobată prin excepție consumă cantitate
    assert world.issues(world.invoice(("1", "10.00", world.line))) == ["quantity"]


def test_totals_within_one_cent_are_accepted(world):
    world.receive("10")
    assert world.status(world.invoice(total=D("100.01"))) == "ready"


def test_price_tolerance_is_an_amount_per_unit(world):
    world.app.config["PRICE_TOLERANCE"] = D("0.50")
    world.receive("10")
    assert world.status(world.invoice(("5", "10.50", world.line))) == "ready"
    assert world.status(world.invoice(("5", "9.49", world.line))) == "blocked"


def test_quantity_over_receipt_refuses_the_exception_even_by_direct_post(world):
    world.receive("4")
    invoice = world.invoice(("10", "11.00", world.line))  # preț (permite) + cantitate (nu)
    assert world.issues(invoice) == ["price", "quantity"]
    response = world.post_approve(invoice, "forțez")
    assert response.status_code == 302
    assert world.status(invoice) == "blocked"
    page = world.accounting.get(f"/contabilitate/facturi/{invoice}").get_data(as_text=True)
    assert "nu permit excepție" in page and "Aprobă cu excepție" not in page


def test_duplicate_invoice_is_refused(world):
    world.invoice(number="FA-1")
    with pytest.raises(BusinessError, match="Există deja"):
        world.invoice(number="fa 1")


def test_invoice_without_order_or_line_is_blocked(world):
    world.receive("10")
    without_order = world.invoice(("1", "10.00", None), order_id=None)
    without_line = world.invoice(("1", "10.00", None))
    for invoice in (without_order, without_line):
        assert (world.status(invoice), world.issues(invoice)) == ("blocked", ["no_order"])
        with pytest.raises(BusinessError):
            world.approve(invoice, "forțez")


def test_eur_invoice_on_a_weekend(world):
    world.receive("10")
    invoice = world.invoice(invoice_date=date(2026, 11, 22), currency="EUR")
    with world.app.app_context():
        found = db.session.get(Invoice, invoice)
        assert (found.exchange_rate, found.rate_date, found.total_ron) == (
            D("5.3000"), date(2026, 11, 20), D("530.00")
        )


def test_invoice_without_rate_is_checked_but_not_approvable(world, bnr):
    bnr.down = True
    invoice = world.invoice(currency="EUR")
    assert (world.status(invoice), world.issues(invoice)) == ("pending_rate", ["currency", "quantity"])
    world.receive("10")
    assert (world.status(invoice), world.issues(invoice)) == ("pending_rate", ["currency"])
    with pytest.raises(BusinessError, match="curs"):
        world.approve(invoice, "x")
    # nu consumă cantitate cât timp nu are curs
    assert world.status(world.invoice()) == "ready"
    bnr.down = False
    with world.app.app_context():
        assert invoices.retry_rates() == (1, 0)
    assert (world.status(invoice), world.issues(invoice)) == ("blocked", ["currency", "quantity"])


def test_ready_invoice_keeps_its_quantity_over_an_older_one(world):
    world.receive("10")
    older = world.invoice(number="V", total=D("1"))  # blocată doar de totaluri
    newer = world.invoice()
    assert [world.status(older), world.status(newer)] == ["blocked", "ready"]
    world.run(invoices.update_invoice, older, world.data(number="V"))  # corectată
    assert [world.status(older), world.status(newer)] == ["blocked", "ready"]


def test_older_blocked_invoice_comes_first_when_goods_arrive(world):
    first, second = world.invoice(), world.invoice()
    world.receive("10")
    assert [world.status(first), world.status(second)] == ["ready", "blocked"]


@pytest.mark.parametrize("action", ["reject", "delete"])
def test_rejecting_or_deleting_frees_the_quantity(world, make_user, action):
    world.receive("10")
    first, second = world.invoice(), world.invoice()
    if action == "reject":
        with pytest.raises(BusinessError):
            world.run(invoices.reject, first, " ")
        world.run(invoices.reject, first, "greșită")
        assert world.status(first) == "rejected"
    else:
        admin = make_user("admin")
        world.run(invoices.request_cancel, first, "greșită")
        with world.app.app_context():
            request_id = invoices.open_cancel_request(first).id
            invoices.decide_cancel(db.session.get(User, admin), request_id, True)
    assert world.status(second) == "ready"
    assert world.issues(first) == []


def test_cancelling_a_receipt_blocks_ready_invoices(world):
    receipt = world.receive("10")
    invoice = world.invoice()
    world.run(receiving.cancel_receipt, receipt, "greșit", role="warehouse")
    assert (world.status(invoice), world.issues(invoice)) == ("blocked", ["quantity"])


def test_receipt_covered_by_an_approved_invoice_cannot_be_cancelled(world):
    first, second = world.receive("6"), world.receive("4")
    world.approve(world.invoice(("6", "10.00", world.line)))
    with pytest.raises(BusinessError, match="factură aprobată"):
        # 10 primite, 6 plătite: anularea celor 6 ar lăsa 4
        world.run(receiving.cancel_receipt, first, "greșit", role="warehouse")
    with world.app.app_context():
        assert orders.accepted_quantities([world.line]) == {world.line: D("10")}
        assert dict((p.id, q) for p, q in receiving.stock_levels()) == {world.product: D("10")}
    world.run(receiving.cancel_receipt, second, "greșit", role="warehouse")  # rămân 6, cât s-a plătit


def test_approval_rechecks_first(world):
    world.receive("10")
    invoice = world.invoice()
    with world.app.app_context():  # simulează o stare veche, rămasă „ready”
        db.session.get(Invoice, invoice).lines[0].quantity = D("11")
        db.session.commit()
    with pytest.raises(BusinessError):
        world.approve(invoice)
    assert world.status(invoice) == "blocked"


def in_parallel(world, task, count):
    barrier = Barrier(count)

    def worker(index):
        with world.app.app_context():
            barrier.wait()
            try:
                task(index)
                return "ok"
            except BusinessError:
                db.session.rollback()
                return "refuzat"

    with ThreadPoolExecutor(count) as pool:
        return sorted(pool.map(worker, range(count)))


def slow_reads(monkeypatch):
    read = orders.accepted_quantities

    def slow(line_ids):
        result = read(line_ids)
        sleep(0.3)
        return result

    monkeypatch.setattr(orders, "accepted_quantities", slow)


def test_simultaneous_invoices_do_not_reserve_the_same_goods(world, monkeypatch):
    world.receive("10")
    data = [world.data(), world.data()]
    slow_reads(monkeypatch)
    in_parallel(world, lambda i: invoices.create_invoice(world.actor("accounting"), data[i]), 2)
    with world.app.app_context():
        statuses = db.session.execute(db.select(Invoice.status).order_by(Invoice.status)).scalars().all()
    assert statuses == ["blocked", "ready"]


def test_simultaneous_exception_approvals_do_not_exceed_goods(world, monkeypatch):
    world.receive("10")
    # amândouă blocate doar de preț, deci niciuna nu rezervă cantitate
    both = [world.invoice(("10", "11.00", world.line)) for _ in range(2)]
    assert [world.issues(invoice) for invoice in both] == [["price"], ["price"]]
    slow_reads(monkeypatch)
    results = in_parallel(
        world, lambda i: invoices.approve(world.actor("accounting"), both[i], "de acord"), 2
    )
    assert results == ["ok", "refuzat"]
    assert sorted(world.status(invoice) for invoice in both) == ["approved", "blocked"]


def test_purchasing_reads_only_blocked_invoices(world):
    world.receive("10")
    ready = world.invoice()
    blocked = world.invoice()
    client = world.login("purchasing@example.com")
    listing = client.get("/achizitii/facturi-blocate").get_data(as_text=True)
    assert "F2" in listing and "F1" not in listing
    page = client.get(f"/achizitii/facturi-blocate/{blocked}")
    assert page.status_code == 200 and "Cantitate mai mare" in page.get_data(as_text=True)
    assert client.get(f"/achizitii/facturi-blocate/{ready}").status_code == 404
    for action in ("aprobare", "respingere"):
        assert client.post(f"/contabilitate/facturi/{blocked}/{action}", data={"reason": "x"}).status_code == 403
    assert world.status(blocked) == "blocked"


def test_invoice_pages_render(world):
    world.receive("10")
    ready = world.invoice()
    html = world.accounting.get(f"/contabilitate/facturi/{ready}").get_data(as_text=True)
    assert "Aprobă factura" in html and "Deja facturat" in html
    assert world.post_approve(ready).status_code == 302
    html = world.accounting.get(f"/contabilitate/facturi/{ready}").get_data(as_text=True)
    assert "Aprobată de" in html
    other = world.invoice()
    world.accounting.post(f"/contabilitate/facturi/{other}/respingere", data={"reason": "dublă"})
    assert "Respinsă: dublă" in world.accounting.get(f"/contabilitate/facturi/{other}").get_data(as_text=True)
