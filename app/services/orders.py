"""Comenzi de achiziție: creare, editare, anulare, linii închise și întârzieri.

Orice modificare blochează întâi comanda, apoi liniile ei în ordinea id-ului.
"""

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import set_committed_value

from ..extensions import db
from ..models import (
    CURRENCIES,
    Invoice,
    InvoiceLine,
    OrderSequence,
    Product,
    PurchaseOrder,
    PurchaseOrderLine,
    Receipt,
    ReceiptLine,
    Supplier,
)
from ..timeutils import local_today
from . import audit
from .errors import BusinessError

ZERO = Decimal("0")


@dataclass
class LineData:
    product_id: int
    quantity: Decimal
    unit_price: Decimal
    id: int | None = None  # linia existentă, la editare


# --- ce a sosit ---------------------------------------------------------------


def accepted_quantities(line_ids):
    """Cantitatea acceptată pentru fiecare linie de comandă, din recepțiile neanulate."""
    if not line_ids:
        return {}
    query = (
        db.select(ReceiptLine.order_line_id, db.func.sum(ReceiptLine.quantity))
        .join(Receipt)
        .where(
            ReceiptLine.order_line_id.in_(line_ids),
            ReceiptLine.status == "accepted",
            Receipt.cancelled_at.is_(None),
        )
        .group_by(ReceiptLine.order_line_id)
    )
    return {line_id: total for line_id, total in db.session.execute(query)}


def has_receipts(order):
    """Are comanda vreo recepție neanulată, direct sau printr-o linie legată de ea?"""
    query = (
        db.select(Receipt.id)
        .outerjoin(ReceiptLine, ReceiptLine.receipt_id == Receipt.id)
        .outerjoin(PurchaseOrderLine, ReceiptLine.order_line_id == PurchaseOrderLine.id)
        .where(
            Receipt.cancelled_at.is_(None),
            db.or_(Receipt.order_id == order.id, PurchaseOrderLine.order_id == order.id),
        )
        .limit(1)
    )
    return db.session.execute(query).first() is not None


# --- calcule ------------------------------------------------------------------


def remaining_quantity(line, accepted):
    return max(line.quantity - accepted.get(line.id, ZERO), ZERO)


def refresh_status(order, lines):
    if order.status == "cancelled":
        return
    accepted = accepted_quantities([line.id for line in lines])
    if all(line.closed_reason or remaining_quantity(line, accepted) == 0 for line in lines):
        order.status = "received"
    elif any(accepted.get(line.id, ZERO) > 0 for line in lines):
        order.status = "partially_received"
    else:
        order.status = "open"


def overdue_lines(today=None):
    """Linii cu termen depășit, neînchise și cu cantitate rămasă: [(linie, rest), ...]."""
    today = today or local_today()
    query = (
        db.select(PurchaseOrderLine)
        .join(PurchaseOrder)
        .where(
            PurchaseOrder.status != "cancelled",
            PurchaseOrder.expected_date < today,
            PurchaseOrderLine.closed_reason.is_(None),
        )
        .options(
            selectinload(PurchaseOrderLine.order).selectinload(PurchaseOrder.supplier),
            selectinload(PurchaseOrderLine.product),
        )
        .order_by(PurchaseOrder.expected_date, PurchaseOrder.id, PurchaseOrderLine.id)
    )
    lines = db.session.execute(query).scalars().all()
    accepted = accepted_quantities([line.id for line in lines])
    result = [(line, remaining_quantity(line, accepted)) for line in lines]
    return [(line, rest) for line, rest in result if rest > 0]


def list_orders():
    query = (
        db.select(PurchaseOrder)
        .options(selectinload(PurchaseOrder.supplier))
        .order_by(PurchaseOrder.id.desc())
    )
    return db.session.execute(query).scalars().all()


# --- validări -----------------------------------------------------------------


def _reason(text):
    text = (text or "").strip()
    if not text or len(text) > 255:
        raise BusinessError("Motivul este obligatoriu (maximum 255 de caractere).")
    return text


def _check_dates(order_date, expected_date):
    if order_date is None or expected_date is None:
        raise BusinessError("Completați data comenzii și data așteptată.")
    if expected_date < order_date:
        raise BusinessError("Data așteptată nu poate fi înaintea datei comenzii.")


def _check_header(supplier_id, order_date, expected_date, currency):
    if supplier_id is None or db.session.get(Supplier, supplier_id) is None:
        raise BusinessError("Alegeți un furnizor.")
    if currency not in CURRENCIES:
        raise BusinessError("Moneda trebuie să fie RON sau EUR.")
    _check_dates(order_date, expected_date)


def _check_lines(lines):
    if not lines:
        raise BusinessError("Comanda trebuie să aibă cel puțin o linie.")
    for line in lines:
        if line.product_id is None or db.session.get(Product, line.product_id) is None:
            raise BusinessError("Alegeți un produs pe fiecare linie.")
        if line.quantity <= 0 or line.unit_price < 0:
            raise BusinessError("Cantitatea trebuie să fie peste 0, iar prețul cel puțin 0.")


def _snapshot(order, lines):
    return {
        "number": order.number,
        "supplier_id": order.supplier_id,
        "order_date": order.order_date.isoformat(),
        "expected_date": order.expected_date.isoformat(),
        "currency": order.currency,
        "status": order.status,
        "lines": [
            {
                "product_id": line.product_id,
                "quantity": f"{line.quantity:.3f}",
                "unit_price": f"{line.unit_price:.2f}",
            }
            for line in lines
        ],
    }


# --- modificări ---------------------------------------------------------------


def _recheck_invoices(order, actor):
    from . import matching  # import local: matching folosește acest modul

    matching.recheck_order(order, actor)


def lock_order(order_id):
    """Blochează comanda și liniile ei și le recitește cu date actuale."""
    order = db.session.get(PurchaseOrder, order_id, with_for_update=True, populate_existing=True)
    if order is None:
        raise BusinessError("Comanda nu există.")
    query = (
        db.select(PurchaseOrderLine)
        .where(PurchaseOrderLine.order_id == order_id)
        .order_by(PurchaseOrderLine.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    set_committed_value(order, "lines", list(db.session.execute(query).scalars()))
    return order


def _check_not_cancelled(order):
    if order.status == "cancelled":
        raise BusinessError("Comanda este anulată.")


def next_number(year):
    # INSERT ... ON DUPLICATE KEY UPDATE blochează rândul anului până la commit,
    # deci două comenzi create simultan nu pot primi același număr.
    statement = mysql_insert(OrderSequence).values(year=year, last_number=1)
    db.session.execute(
        statement.on_duplicate_key_update(last_number=OrderSequence.last_number + 1)
    )
    number = db.session.execute(
        db.select(OrderSequence.last_number).where(OrderSequence.year == year).with_for_update()
    ).scalar_one()
    return f"PO-{year}-{number:04d}"


def create_order(actor, *, supplier_id, order_date, expected_date, currency, lines):
    _check_header(supplier_id, order_date, expected_date, currency)
    _check_lines(lines)
    order = PurchaseOrder(
        number=next_number(order_date.year),
        supplier_id=supplier_id,
        order_date=order_date,
        expected_date=expected_date,
        currency=currency,
        status="open",
        created_by_id=actor.id,
        lines=[
            PurchaseOrderLine(
                product_id=line.product_id, quantity=line.quantity, unit_price=line.unit_price
            )
            for line in lines
        ],
    )
    db.session.add(order)
    db.session.flush()
    audit.record("order_created", "purchase_order", order.id, user=actor,
                 new=_snapshot(order, order.lines))
    db.session.commit()
    return order


def update_order(actor, order_id, *, supplier_id, order_date, expected_date, currency, lines):
    """Editare completă, permisă doar cât timp comanda nu are recepții."""
    _check_header(supplier_id, order_date, expected_date, currency)
    _check_lines(lines)
    order = lock_order(order_id)
    _check_not_cancelled(order)
    if has_receipts(order):
        raise BusinessError("Comanda are recepții: se mai poate schimba doar data așteptată.")
    if order.status == "received":
        raise BusinessError("Comanda este primită. Redeschideți o linie înainte de editare.")

    old = _snapshot(order, order.lines)
    existing = {line.id: line for line in order.lines}
    kept = []
    for data in lines:
        if data.id is None:
            line = PurchaseOrderLine()
        elif data.id in existing:
            line = existing.pop(data.id)
        else:
            raise BusinessError("Una dintre linii nu mai aparține comenzii. Reîncărcați pagina.")
        line.product_id = data.product_id
        line.quantity = data.quantity
        line.unit_price = data.unit_price
        kept.append(line)

    # O linie care apare într-o recepție (chiar anulată) face parte din istoric.
    if existing and db.session.execute(
        db.select(ReceiptLine.id).where(ReceiptLine.order_line_id.in_(existing)).limit(1)
    ).first():
        raise BusinessError("O linie care apare într-o recepție nu poate fi scoasă din comandă.")
    # La fel pentru facturi, inclusiv cele șterse, care rămân în istoric.
    if existing and db.session.execute(
        db.select(InvoiceLine.id).where(InvoiceLine.order_line_id.in_(existing)).limit(1)
    ).first():
        raise BusinessError("O linie care apare pe o factură nu poate fi scoasă din comandă.")
    if supplier_id != order.supplier_id and db.session.execute(
        db.select(Invoice.id).where(Invoice.order_id == order.id).limit(1)
    ).first():
        raise BusinessError("Comanda are facturi: furnizorul nu mai poate fi schimbat.")

    order.supplier_id = supplier_id
    order.order_date = order_date
    order.expected_date = expected_date
    order.currency = currency
    order.lines = kept  # liniile scoase se șterg; valorile vechi rămân în audit
    db.session.flush()
    refresh_status(order, kept)

    new = _snapshot(order, kept)
    if new != old:
        audit.record("order_updated", "purchase_order", order.id, user=actor, old=old, new=new)
    _recheck_invoices(order, actor)
    db.session.commit()
    return order


def change_expected_date(actor, order_id, expected_date):
    order = lock_order(order_id)
    _check_not_cancelled(order)
    _check_dates(order.order_date, expected_date)
    old = order.expected_date
    if old != expected_date:
        order.expected_date = expected_date
        audit.record(
            "order_updated", "purchase_order", order.id, user=actor,
            old={"expected_date": old.isoformat()},
            new={"expected_date": expected_date.isoformat()},
        )
    db.session.commit()
    return order


def cancel_order(actor, order_id, reason):
    reason = _reason(reason)
    order = lock_order(order_id)
    _check_not_cancelled(order)
    if has_receipts(order):
        raise BusinessError("O comandă cu recepții nu poate fi anulată.")
    old_status = order.status
    order.status = "cancelled"
    order.cancel_reason = reason
    audit.record(
        "order_cancelled", "purchase_order", order.id, user=actor,
        old={"status": old_status}, new={"status": "cancelled", "reason": reason},
    )
    _recheck_invoices(order, actor)
    db.session.commit()
    return order


def _lock_line(line_id):
    order_id = db.session.execute(
        db.select(PurchaseOrderLine.order_id).where(PurchaseOrderLine.id == line_id)
    ).scalar_one_or_none()
    if order_id is None:
        raise BusinessError("Linia nu există.")
    order = lock_order(order_id)
    line = next((item for item in order.lines if item.id == line_id), None)
    if line is None:
        raise BusinessError("Linia nu există.")
    _check_not_cancelled(order)
    return order, line


def close_line(actor, line_id, reason):
    reason = _reason(reason)
    order, line = _lock_line(line_id)
    if line.closed_reason:
        raise BusinessError("Linia este deja închisă.")
    if remaining_quantity(line, accepted_quantities([line.id])) == 0:
        raise BusinessError("Linia nu mai are cantitate de primit.")
    old_status = order.status
    line.closed_reason = reason
    refresh_status(order, order.lines)
    audit.record(
        "order_line_closed", "purchase_order_line", line.id, user=actor,
        old={"order_status": old_status},
        new={"order": order.number, "order_status": order.status, "reason": reason},
    )
    db.session.commit()
    return order


def reopen_line(actor, line_id):
    order, line = _lock_line(line_id)
    if not line.closed_reason:
        raise BusinessError("Linia nu este închisă.")
    old = {"order_status": order.status, "reason": line.closed_reason}
    line.closed_reason = None
    refresh_status(order, order.lines)
    audit.record(
        "order_line_reopened", "purchase_order_line", line.id, user=actor,
        old=old, new={"order": order.number, "order_status": order.status},
    )
    db.session.commit()
    return order
