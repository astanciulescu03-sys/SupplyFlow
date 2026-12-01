"""Facturi: introducere, editare, curs, cereri de ștergere.

Cursul se citește înainte de blocarea rândurilor, ca un apel lent la BNR să nu țină blocări.
Ordinea blocării: comenzi (după id) -> linii de comandă -> facturi. Verificarea e în matching.py.
"""

import logging
import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from ..extensions import db
from ..models import (
    CURRENCIES,
    EDITABLE_STATUSES,
    Invoice,
    InvoiceCancelRequest,
    InvoiceLine,
    PurchaseOrder,
    PurchaseOrderLine,
    Supplier,
)
from ..timeutils import local_today, utcnow
from . import audit, exchange, matching, orders
from .errors import BusinessError

CENT = Decimal("0.01")
MAX_MONEY = Decimal("9999999999.99")  # Numeric(12,2)
log = logging.getLogger(__name__)


@dataclass
class LineData:
    description: str
    quantity: Decimal
    unit_price: Decimal
    vat_rate: Decimal
    order_line_id: int | None = None


@dataclass
class InvoiceData:
    supplier_id: int | None
    order_id: int | None
    number: str
    invoice_date: date | None
    due_date: date | None
    currency: str
    net_total: Decimal
    vat_total: Decimal
    total: Decimal
    lines: list


# --- calcule ------------------------------------------------------------------


def normalize_number(number):
    """Fără diferență între litere mari și mici, spații și - / . _"""
    return re.sub(r"[\s\-/._]+", "", number or "").upper()


def _money(value):
    return value.quantize(CENT, ROUND_HALF_UP)


def line_amounts(line):
    """(net, TVA) pentru o linie, rotunjite pe linie."""
    net = _money(line.quantity * line.unit_price)
    return net, _money(net * line.vat_rate / 100)


def computed_totals(lines):
    amounts = [line_amounts(line) for line in lines]
    net = sum((item[0] for item in amounts), Decimal("0.00"))
    vat = sum((item[1] for item in amounts), Decimal("0.00"))
    return net, vat, net + vat


def computed_totals_ron(invoice):
    """(net, TVA, total) calculate din linii, în lei, doar pentru afișare. None dacă nu e cazul.

    TVA este diferența dintre total și net, ca rândurile să se adune fără diferențe de un ban.
    """
    if invoice.currency == "RON" or invoice.exchange_rate is None:
        return None
    net, _, total = computed_totals(invoice.lines)
    net, total = _money(net * invoice.exchange_rate), _money(total * invoice.exchange_rate)
    return net, total - net, total


def _apply_rate(invoice, rate):
    if rate is None:
        invoice.exchange_rate = invoice.rate_date = invoice.rate_source = invoice.total_ron = None
        return
    total_ron = _money(invoice.total * rate.value)
    if total_ron > MAX_MONEY:
        raise BusinessError("Totalul în RON depășește valoarea maximă acceptată.")
    invoice.exchange_rate = rate.value
    invoice.rate_date = rate.date
    invoice.rate_source = rate.source
    invoice.total_ron = total_ron


def _unchecked_status(invoice):
    """Stare provizorie, fără cantitate rezervată, până la verificare."""
    invoice.status = "blocked" if invoice.exchange_rate is not None else "pending_rate"


def _recheck(invoice, locked_orders, actor):
    for order in locked_orders:
        matching.recheck_order(order, actor)
    if invoice.order_id is None:
        matching.recheck_invoice_without_order(invoice, actor)


def _lock_orders(*order_ids):
    return [orders.lock_order(item) for item in sorted({item for item in order_ids if item})]


def _lock_with_order(invoice_id):
    """Blochează comanda facturii, apoi factura. Întoarce (comenzi blocate, factura)."""
    row = db.session.execute(db.select(Invoice.order_id).where(Invoice.id == invoice_id)).first()
    if row is None:
        raise BusinessError("Factura nu există.")
    locked = _lock_orders(row.order_id)
    invoice = lock_invoice(invoice_id)
    if invoice.order_id != row.order_id:
        raise BusinessError("Factura s-a schimbat între timp. Reîncărcați pagina.")
    return locked, invoice


# --- validări -----------------------------------------------------------------


def _validate(data):
    number = (data.number or "").strip()
    if not number or len(number) > 50 or not normalize_number(number):
        raise BusinessError("Numărul facturii este obligatoriu (maximum 50 de caractere).")
    if data.supplier_id is None or db.session.get(Supplier, data.supplier_id) is None:
        raise BusinessError("Alegeți un furnizor.")
    if data.currency not in CURRENCIES:
        raise BusinessError("Moneda trebuie să fie RON sau EUR.")
    if data.invoice_date is None:
        raise BusinessError("Completați data facturii.")
    if data.invoice_date > local_today():
        raise BusinessError("Data facturii nu poate fi în viitor.")
    if data.invoice_date.year < 2005:
        raise BusinessError("Verificați anul din data facturii.")
    for value in (data.net_total, data.vat_total, data.total):
        if value < 0 or value > MAX_MONEY:
            raise BusinessError("Totalurile trebuie să fie de la 0 în sus.")

    allowed_lines = set()
    if data.order_id is not None:
        order = db.session.get(PurchaseOrder, data.order_id)
        if order is None or order.supplier_id != data.supplier_id:
            raise BusinessError("Comanda aleasă nu aparține acestui furnizor.")
        allowed_lines = set(db.session.execute(
            db.select(PurchaseOrderLine.id).where(PurchaseOrderLine.order_id == data.order_id)
        ).scalars())

    if not data.lines:
        raise BusinessError("Factura trebuie să aibă cel puțin o linie.")
    for line in data.lines:
        description = (line.description or "").strip()
        if not description or len(description) > 255:
            raise BusinessError("Fiecare linie are nevoie de o descriere (maximum 255 de caractere).")
        if line.order_line_id is not None and line.order_line_id not in allowed_lines:
            raise BusinessError("O linie de comandă aleasă nu aparține comenzii facturii.")
        if line.quantity <= 0 or line.unit_price < 0 or not 0 <= line.vat_rate <= 100:
            raise BusinessError("Verificați cantitatea, prețul și cota de TVA de pe fiecare linie.")


def _snapshot(invoice):
    return {
        "supplier_id": invoice.supplier_id,
        "order_id": invoice.order_id,
        "number": invoice.number,
        "invoice_date": invoice.invoice_date.isoformat(),
        "due_date": invoice.due_date.isoformat() if invoice.due_date else None,
        "currency": invoice.currency,
        "net_total": f"{invoice.net_total:.2f}",
        "vat_total": f"{invoice.vat_total:.2f}",
        "total": f"{invoice.total:.2f}",
        "status": invoice.status,
        "exchange_rate": f"{invoice.exchange_rate:.4f}" if invoice.exchange_rate is not None else None,
        "total_ron": f"{invoice.total_ron:.2f}" if invoice.total_ron is not None else None,
        "lines": [
            {
                "description": line.description,
                "order_line_id": line.order_line_id,
                "quantity": f"{line.quantity:.3f}",
                "unit_price": f"{line.unit_price:.2f}",
                "vat_rate": f"{line.vat_rate:.2f}",
            }
            for line in invoice.lines
        ],
    }


def _fill(invoice, data):
    invoice.supplier_id = data.supplier_id
    invoice.order_id = data.order_id
    invoice.number = data.number.strip()
    invoice.number_normalized = invoice.number_key = normalize_number(data.number)
    invoice.invoice_date = data.invoice_date
    invoice.due_date = data.due_date
    invoice.currency = data.currency
    invoice.net_total = data.net_total
    invoice.vat_total = data.vat_total
    invoice.total = data.total
    invoice.lines = [
        InvoiceLine(
            description=line.description.strip(), order_line_id=line.order_line_id,
            quantity=line.quantity, unit_price=line.unit_price, vat_rate=line.vat_rate,
        )
        for line in data.lines
    ]


def _flush_unique(actor, data, invoice_id=None):
    """Salvează; la număr dublat refuză și notează încercarea în audit."""
    try:
        db.session.flush()
    except IntegrityError as error:
        db.session.rollback()
        if "number_key" not in str(error.orig) and "uq_invoices_supplier_id" not in str(error.orig):
            raise
        audit.record(
            "invoice_duplicate_refused", "invoice", invoice_id, user=actor,
            new={"supplier_id": data.supplier_id, "number": data.number.strip()},
        )
        db.session.commit()
        raise BusinessError(
            f"Există deja o factură cu numărul {data.number.strip()} de la acest furnizor."
        ) from None


# --- introducere și editare ---------------------------------------------------


def create_invoice(actor, data):
    _validate(data)
    actor_id = actor.id
    rate = exchange.get_rate(data.currency, data.invoice_date)

    locked = _lock_orders(data.order_id)
    invoice = Invoice(created_by_id=actor_id, status="pending_rate")
    _fill(invoice, data)
    _apply_rate(invoice, rate)
    _unchecked_status(invoice)
    db.session.add(invoice)
    _flush_unique(actor, data)
    audit.record("invoice_created", "invoice", invoice.id, user=actor, new=_snapshot(invoice))
    _recheck(invoice, locked, actor)
    db.session.commit()
    return invoice


def lock_invoice(invoice_id):
    query = (
        db.select(Invoice)
        .where(Invoice.id == invoice_id)
        .options(selectinload(Invoice.lines))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    invoice = db.session.execute(query).scalar_one_or_none()
    if invoice is None:
        raise BusinessError("Factura nu există.")
    return invoice


def update_invoice(actor, invoice_id, data):
    _validate(data)
    current = db.session.get(Invoice, invoice_id)
    if current is None:
        raise BusinessError("Factura nu există.")
    # Cursul se ia din nou doar dacă lipsea sau dacă s-au schimbat data ori moneda.
    needs_rate = (
        current.exchange_rate is None
        or current.invoice_date != data.invoice_date
        or current.currency != data.currency
    )
    old_order_id = current.order_id
    seen = (current.invoice_date, current.currency, current.exchange_rate, old_order_id)
    rate = exchange.get_rate(data.currency, data.invoice_date) if needs_rate else None

    locked = _lock_orders(old_order_id, data.order_id)
    invoice = lock_invoice(invoice_id)
    if invoice.status not in EDITABLE_STATUSES:
        raise BusinessError("Doar facturile neaprobate și nerespinse pot fi editate.")
    if (invoice.invoice_date, invoice.currency, invoice.exchange_rate, invoice.order_id) != seen:
        raise BusinessError("Factura s-a schimbat între timp. Reîncărcați pagina.")
    if not needs_rate:
        rate = exchange.Rate(invoice.exchange_rate, invoice.rate_date, invoice.rate_source)

    old = _snapshot(invoice)
    _fill(invoice, data)
    _apply_rate(invoice, rate)
    _unchecked_status(invoice)  # o factură editată își pierde rezervarea și se verifică din nou
    _flush_unique(actor, data, invoice_id)
    audit.record("invoice_updated", "invoice", invoice.id, user=actor, old=old, new=_snapshot(invoice))
    _recheck(invoice, locked, actor)
    db.session.commit()
    return invoice


# --- curs ---------------------------------------------------------------------


def retry_rates():
    """Încearcă din nou cursul pentru facturile pending_rate. Întoarce (rezolvate, rămase)."""
    pending = db.session.execute(
        db.select(Invoice.id, Invoice.currency, Invoice.invoice_date)
        .where(Invoice.status == "pending_rate")
        .order_by(Invoice.id)
    ).all()
    solved = 0
    for invoice_id, currency, invoice_date in pending:
        try:
            rate = exchange.get_rate(currency, invoice_date)
            if rate is None:
                continue
            locked, invoice = _lock_with_order(invoice_id)
            if (invoice.status, invoice.currency, invoice.invoice_date) != (
                "pending_rate", currency, invoice_date
            ):
                db.session.rollback()
                continue
            _apply_rate(invoice, rate)
            _unchecked_status(invoice)
            _recheck(invoice, locked, None)
            audit.record(
                "invoice_rate_set", "invoice", invoice.id,
                old={"status": "pending_rate"},
                new={"status": invoice.status, "exchange_rate": f"{rate.value:.4f}",
                     "rate_date": rate.date.isoformat(), "total_ron": f"{invoice.total_ron:.2f}"},
            )
            db.session.commit()
            solved += 1
        except Exception:  # o factură cu probleme nu le oprește pe celelalte
            db.session.rollback()
            log.exception("Cursul nu a putut fi salvat pentru factura %s", invoice_id)
    return solved, len(pending) - solved


# --- aprobare și respingere ---------------------------------------------------


def approve(actor, invoice_id, reason=None):
    """Reverifică și aprobă în aceeași tranzacție. Motivul e necesar doar pentru excepție."""
    reason = (reason or "").strip()
    if len(reason) > 255:
        raise BusinessError("Motivul poate avea maximum 255 de caractere.")
    locked, invoice = _lock_with_order(invoice_id)
    if invoice.status not in matching.OPEN_STATUSES:
        raise BusinessError("Factura nu mai poate fi aprobată.")
    _recheck(invoice, locked, actor)

    def refuse(message):
        db.session.commit()  # rezultatul reverificării rămâne salvat
        raise BusinessError(message)

    issues = matching.active_issues(invoice.id)
    exception = invoice.status == "blocked"
    if invoice.status == "pending_rate":
        refuse("Factura nu are încă un curs și nu poate fi aprobată.")
    if exception:
        if not all(issue.can_override for issue in issues):
            refuse("Factura are probleme care nu permit aprobarea, nici cu excepție.")
        if not reason:
            refuse("Aprobarea cu excepție cere un motiv.")

    old_status = invoice.status
    invoice.status = "approved"
    invoice.approved_by_id = actor.id
    invoice.approved_at = utcnow()
    invoice.decision_reason = reason if exception else None
    audit.record(
        "invoice_approved", "invoice", invoice.id, user=actor,
        old={"status": old_status},
        new={
            "status": "approved",
            "exception": exception,
            "reason": invoice.decision_reason,
            "issues": [issue.details for issue in issues],
        },
    )
    for order in locked:
        matching.recheck_order(order, actor)
    db.session.commit()
    return invoice


def reject(actor, invoice_id, reason):
    reason = (reason or "").strip()
    if not reason or len(reason) > 255:
        raise BusinessError("Respingerea cere un motiv (maximum 255 de caractere).")
    locked, invoice = _lock_with_order(invoice_id)
    if invoice.status not in matching.OPEN_STATUSES:
        raise BusinessError("Factura nu mai poate fi respinsă.")
    old_status = invoice.status
    invoice.status = "rejected"
    invoice.decision_reason = reason
    matching.close_issues(invoice)
    audit.record("invoice_rejected", "invoice", invoice.id, user=actor,
                 old={"status": old_status}, new={"status": "rejected", "reason": reason})
    for order in locked:
        matching.recheck_order(order, actor)
    db.session.commit()
    return invoice


def blocked_invoices():
    """Pentru Achiziții: doar facturile blocate, în citire."""
    query = (
        db.select(Invoice)
        .where(Invoice.status == "blocked")
        .options(selectinload(Invoice.supplier), selectinload(Invoice.order))
        .order_by(Invoice.id)
    )
    return [(invoice, matching.active_issues(invoice.id)) for invoice in db.session.execute(query).scalars()]


# --- cereri de ștergere -------------------------------------------------------


def open_cancel_request(invoice_id):
    return db.session.execute(
        db.select(InvoiceCancelRequest).where(
            InvoiceCancelRequest.invoice_id == invoice_id,
            InvoiceCancelRequest.approved.is_(None),
        )
    ).scalar_one_or_none()


def request_cancel(actor, invoice_id, reason):
    reason = (reason or "").strip()
    if not reason or len(reason) > 255:
        raise BusinessError("Motivul este obligatoriu (maximum 255 de caractere).")
    invoice = lock_invoice(invoice_id)
    if invoice.status in ("approved", "cancelled"):
        raise BusinessError("Doar facturile neaprobate pot fi șterse.")
    if open_cancel_request(invoice_id):
        raise BusinessError("Există deja o cerere de ștergere pentru această factură.")
    request = InvoiceCancelRequest(invoice_id=invoice_id, reason=reason, requested_by_id=actor.id)
    db.session.add(request)
    db.session.flush()
    audit.record("invoice_cancel_requested", "invoice", invoice_id, user=actor,
                 new={"request_id": request.id, "reason": reason})
    db.session.commit()
    return request


def decide_cancel(actor, request_id, approve):
    invoice_id = db.session.execute(
        db.select(InvoiceCancelRequest.invoice_id).where(InvoiceCancelRequest.id == request_id)
    ).scalar_one_or_none()
    if invoice_id is None:
        raise BusinessError("Cererea nu există.")
    locked, invoice = _lock_with_order(invoice_id)
    request = db.session.get(
        InvoiceCancelRequest, request_id, with_for_update=True, populate_existing=True
    )
    if request.approved is not None:
        raise BusinessError("Cererea a fost deja rezolvată.")
    if approve and invoice.status in ("approved", "cancelled"):
        raise BusinessError("Factura nu mai poate fi ștearsă: puteți doar refuza cererea.")

    request.approved = approve
    request.decided_by_id = actor.id
    request.decided_at = utcnow()
    old_status = invoice.status
    if approve:
        invoice.status = "cancelled"
        invoice.number_key = None  # numărul poate fi folosit din nou
        matching.close_issues(invoice)
        for order in locked:
            matching.recheck_order(order, actor)  # cantitatea eliberată poate debloca alte facturi
    audit.record(
        "invoice_cancel_approved" if approve else "invoice_cancel_refused",
        "invoice", invoice.id, user=actor,
        old={"status": old_status}, new={"status": invoice.status, "request_id": request.id},
    )
    db.session.commit()
    return request


@dataclass(frozen=True)
class CancelRequestView:
    """Ce vede administratorul: fără sume și fără linii."""

    id: int
    created_at: object
    supplier: str
    number: str
    requested_by: str
    reason: str


def pending_cancel_requests():
    query = (
        db.select(InvoiceCancelRequest)
        .where(InvoiceCancelRequest.approved.is_(None))
        .options(
            selectinload(InvoiceCancelRequest.invoice).selectinload(Invoice.supplier),
            selectinload(InvoiceCancelRequest.requested_by),
        )
        .order_by(InvoiceCancelRequest.id)
    )
    return [
        CancelRequestView(item.id, item.created_at, item.invoice.supplier.name,
                          item.invoice.number, item.requested_by.name, item.reason)
        for item in db.session.execute(query).scalars()
    ]


# --- citire -------------------------------------------------------------------


def list_invoices():
    query = (
        db.select(Invoice)
        .where(Invoice.status != "cancelled")
        .options(selectinload(Invoice.supplier), selectinload(Invoice.order))
        .order_by(Invoice.id.desc())
    )
    return db.session.execute(query).scalars().all()


def supplier_orders(supplier_id):
    query = (
        db.select(PurchaseOrder)
        .where(PurchaseOrder.supplier_id == supplier_id, PurchaseOrder.status != "cancelled")
        .order_by(PurchaseOrder.id.desc())
    )
    return db.session.execute(query).scalars().all()


def order_has_invoices(order_id):
    query = db.select(Invoice.id).where(Invoice.order_id == order_id, Invoice.status != "cancelled")
    return db.session.execute(query.limit(1)).first() is not None
