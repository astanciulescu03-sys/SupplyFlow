"""Verificarea facturilor față de comandă și de ce a sosit.

Se rulează cu comanda deja blocată, deci doar o cerere o dată calculează cantitățile ei.

Cantitate disponibilă pe o linie de comandă = acceptat - cantitățile din facturile ready și
approved (fără factura verificată). Facturile blocked, pending_rate și rejected nu consumă.
O factură ready își păstrează cantitatea: facturile ready se verifică înaintea celorlalte,
fiecare grup în ordinea introducerii.
"""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from flask import current_app
from sqlalchemy.orm import selectinload

from ..extensions import db
from ..models import Invoice, InvoiceIssue, InvoiceLine
from ..timeutils import utcnow
from . import audit, orders

ZERO = Decimal("0")
TOTALS_TOLERANCE = Decimal("0.01")
OPEN_STATUSES = ("pending_rate", "blocked", "ready")
CONSUMING_STATUSES = ("ready", "approved")

ISSUE_LABELS = {
    "no_order": "Fără comandă sau linie fără linie de comandă",
    "quantity": "Cantitate mai mare decât cea disponibilă",
    "price": "Preț diferit de cel din comandă",
    "currency": "Monedă diferită de a comenzii",
    "totals": "Totaluri diferite de calculul din linii",
}
OVERRIDABLE = {"price", "currency", "totals"}


@dataclass(frozen=True)
class Issue:
    type: str
    details: str

    @property
    def can_override(self):
        return self.type in OVERRIDABLE


def _quantity_by_order_line(invoice):
    totals = defaultdict(lambda: ZERO)
    for line in invoice.lines:
        if line.order_line_id is not None:
            totals[line.order_line_id] += line.quantity
    return totals


def _number(value):
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def find_issues(invoice, order, accepted, consumed):
    """Problemele unei facturi. consumed: cantități deja ocupate de alte facturi."""
    from .invoices import computed_totals  # import local: invoices folosește acest modul

    issues = []
    if order is None:
        issues.append(Issue("no_order", "Factura nu este legată de o comandă."))
    else:
        for line in invoice.lines:
            if line.order_line_id is None:
                issues.append(Issue("no_order", f"Linia „{line.description}” nu are linie de comandă."))

        order_lines = {line.id: line for line in order.lines}
        for line_id, quantity in sorted(_quantity_by_order_line(invoice).items()):
            available = max(accepted.get(line_id, ZERO) - consumed.get(line_id, ZERO), ZERO)
            if quantity > available:
                product = order_lines[line_id].product
                issues.append(Issue(
                    "quantity",
                    f"{product.sku}: facturat {_number(quantity)}, disponibil {_number(available)} {product.unit}.",
                ))

        if invoice.currency != order.currency:
            # Prețurile nu se compară între monede diferite.
            issues.append(Issue("currency", f"Factura este în {invoice.currency}, comanda în {order.currency}."))
        else:
            tolerance = current_app.config["PRICE_TOLERANCE"]
            for line in invoice.lines:
                if line.order_line_id is None:
                    continue
                expected = order_lines[line.order_line_id].unit_price
                if abs(line.unit_price - expected) > tolerance:
                    product = order_lines[line.order_line_id].product
                    issues.append(Issue(
                        "price",
                        f"{product.sku}: preț facturat {line.unit_price:.2f}, în comandă {expected:.2f} {order.currency}.",
                    ))

    declared = (invoice.net_total, invoice.vat_total, invoice.total)
    labels = ("Total net", "TVA", "Total")
    for label, value, computed in zip(labels, declared, computed_totals(invoice.lines)):
        if abs(value - computed) > TOTALS_TOLERANCE:
            issues.append(Issue("totals", f"{label}: pe factură {value:.2f}, calculat {computed:.2f}."))

    # Două linii identice produc aceeași problemă o singură dată.
    return list(dict.fromkeys(issues))


def active_issues(invoice_id):
    query = (
        db.select(InvoiceIssue)
        .where(InvoiceIssue.invoice_id == invoice_id, InvoiceIssue.resolved_at.is_(None))
        .order_by(InvoiceIssue.id)
        .execution_options(populate_existing=True)
    )
    return db.session.execute(query).scalars().all()


def close_issues(invoice):
    """Pentru facturi respinse sau șterse: problemele nu mai sunt active."""
    for issue in active_issues(invoice.id):
        issue.resolved_at = utcnow()


def _apply(invoice, issues, actor):
    """Salvează problemele și starea; notează în audit doar dacă s-a schimbat ceva."""
    current = {(issue.type, issue.details): issue for issue in active_issues(invoice.id)}
    found = {(issue.type, issue.details): issue for issue in issues}

    old_status = invoice.status
    if invoice.exchange_rate is None:
        invoice.status = "pending_rate"
    else:
        invoice.status = "blocked" if issues else "ready"

    for key, row in current.items():
        if key not in found:
            row.resolved_at = utcnow()
    for key, issue in found.items():
        if key not in current:
            db.session.add(InvoiceIssue(
                invoice_id=invoice.id, type=issue.type, details=issue.details,
                can_override=issue.can_override,
            ))

    if invoice.status != old_status or current.keys() != found.keys():
        audit.record(
            "invoice_checked", "invoice", invoice.id, user=actor,
            old={"status": old_status},
            new={"status": invoice.status, "issues": [issue.details for issue in issues]},
        )
    db.session.flush()


def _order_invoices(order_id):
    query = (
        db.select(Invoice)
        .where(Invoice.order_id == order_id, Invoice.status.in_(OPEN_STATUSES + ("approved",)))
        .options(selectinload(Invoice.lines))
        .order_by(Invoice.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return db.session.execute(query).scalars().all()


def recheck_order(order, actor=None):
    """Reverifică facturile neaprobate ale unei comenzi. Comanda trebuie să fie deja blocată."""
    db.session.flush()
    found = _order_invoices(order.id)
    accepted = orders.accepted_quantities([line.id for line in order.lines])

    consumed = defaultdict(lambda: ZERO)

    def consume(invoice):
        for line_id, quantity in _quantity_by_order_line(invoice).items():
            consumed[line_id] += quantity

    for invoice in found:
        if invoice.status == "approved":
            consume(invoice)

    open_invoices = [invoice for invoice in found if invoice.status != "approved"]
    # Cele ready întâi (își păstrează cantitatea), apoi restul; fiecare grup în ordinea introducerii.
    open_invoices.sort(key=lambda invoice: (invoice.status != "ready", invoice.id))
    for invoice in open_invoices:
        _apply(invoice, find_issues(invoice, order, accepted, consumed), actor)
        if invoice.status == "ready":
            consume(invoice)


def recheck_invoice_without_order(invoice, actor=None):
    db.session.flush()
    _apply(invoice, find_issues(invoice, None, {}, {}), actor)


def approved_quantities(line_ids):
    """Cantitățile din facturile aprobate, pe linie de comandă."""
    if not line_ids:
        return {}
    query = (
        db.select(InvoiceLine.order_line_id, db.func.sum(InvoiceLine.quantity))
        .join(Invoice, Invoice.id == InvoiceLine.invoice_id)
        .where(InvoiceLine.order_line_id.in_(line_ids), Invoice.status == "approved")
        .group_by(InvoiceLine.order_line_id)
    )
    return dict(db.session.execute(query).all())


def comparison(invoice):
    """Rândurile ecranului comandat / acceptat / deja facturat / factura curentă."""
    if invoice.order is None:
        return []
    line_ids = [line.id for line in invoice.order.lines]
    accepted = orders.accepted_quantities(line_ids)
    query = (
        db.select(InvoiceLine.order_line_id, db.func.sum(InvoiceLine.quantity))
        .join(Invoice, Invoice.id == InvoiceLine.invoice_id)
        .where(
            InvoiceLine.order_line_id.in_(line_ids),
            Invoice.status.in_(CONSUMING_STATUSES),
            Invoice.id != invoice.id,
        )
        .group_by(InvoiceLine.order_line_id)
    )
    invoiced = dict(db.session.execute(query).all())
    current = _quantity_by_order_line(invoice)
    return [
        {
            "line": line,
            "accepted": accepted.get(line.id, ZERO),
            "invoiced": invoiced.get(line.id, ZERO),
            "current": current.get(line.id, ZERO),
            "prices": sorted({item.unit_price for item in invoice.lines if item.order_line_id == line.id}),
        }
        for line in invoice.order.lines
    ]
