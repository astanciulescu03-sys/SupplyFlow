"""Recepții, decizii pentru marfa în așteptare, anulare, regularizare și stoc.

Ordinea blocării este aceeași peste tot, ca să nu apară blocaje reciproce:
recepții (după id) -> comenzi (după id) -> linii de comandă (după id).

După fiecare recepție, decizie sau anulare se reverifică facturile comenzilor atinse.
"""

import re
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from ..extensions import db
from ..models import (
    CURRENCIES,
    Product,
    PurchaseOrder,
    PurchaseOrderLine,
    Receipt,
    ReceiptLine,
    StockMovement,
    Supplier,
)
from ..timeutils import local_today, utcnow
from . import audit, matching, orders, stock, stock_alerts
from .errors import BusinessError

ZERO = Decimal("0")
_TOKEN = re.compile(r"[0-9a-f]{32}")


@dataclass
class ExtraLine:
    """Marfă care nu corespunde unei linii din comandă."""

    quantity: Decimal
    product_id: int | None = None
    description: str | None = None


def _optional(text, label, max_length):
    text = (text or "").strip()
    if len(text) > max_length:
        raise BusinessError(f"{label}: maximum {max_length} de caractere.")
    return text or None


def _reason(text):
    text = (text or "").strip()
    if not text or len(text) > 255:
        raise BusinessError("Motivul este obligatoriu (maximum 255 de caractere).")
    return text


def _move(line, kind):
    sign = 1 if kind == "receipt" else -1
    db.session.add(StockMovement(
        product_id=line.product_id, quantity=sign * line.quantity,
        type=kind, receipt_line_id=line.id,
    ))


def _snapshot(line):
    return {
        "line_id": line.id,
        "product_id": line.product_id,
        "description": line.description,
        "order_line_id": line.order_line_id,
        "quantity": f"{line.quantity:.3f}",
        "status": line.status,
    }


def _by_token(token):
    return db.session.execute(
        db.select(Receipt).where(Receipt.submit_token == token)
    ).scalar_one_or_none()


# --- recepție -----------------------------------------------------------------


def _order_lines(order, quantities):
    """Desparte ce s-a primit pe o linie de comandă în parte acceptată și surplus."""
    lines_by_id = {line.id: line for line in order.lines}
    if not set(quantities) <= set(lines_by_id):
        raise BusinessError("O linie nu aparține comenzii. Reîncărcați pagina.")
    accepted = orders.accepted_quantities(list(quantities))

    result = []
    for line_id in sorted(quantities):
        line, quantity = lines_by_id[line_id], quantities[line_id]
        if quantity <= 0:
            raise BusinessError("Cantitățile trebuie să fie peste 0.")
        # Pe o linie închisă nu se mai acceptă nimic automat.
        open_quantity = ZERO if line.closed_reason else orders.remaining_quantity(line, accepted)
        accepted_part = min(quantity, open_quantity)
        for part, status in ((accepted_part, "accepted"), (quantity - accepted_part, "pending")):
            if part > 0:
                result.append(ReceiptLine(
                    product_id=line.product_id, order_line_id=line.id,
                    quantity=part, status=status,
                ))
    return result


def _extra_lines(extras):
    result = []
    for extra in extras:
        description = None
        if extra.product_id is None:
            description = _optional(extra.description, "Descriere", 255)
            if description is None:
                raise BusinessError("Alegeți un produs sau scrieți o descriere pentru marfa necomandată.")
        elif db.session.get(Product, extra.product_id) is None:
            raise BusinessError("Produsul ales nu există.")
        if extra.quantity <= 0:
            raise BusinessError("Cantitățile trebuie să fie peste 0.")
        result.append(ReceiptLine(
            product_id=extra.product_id, description=description,
            quantity=extra.quantity, status="pending",
        ))
    return result


def create_receipt(actor, *, token, received_at, supplier_id=None, order_id=None,
                   delivery_note=None, notes=None, order_quantities=None, extras=()):
    """Întoarce (recepția, True) sau (recepția existentă, False) la trimitere repetată."""
    if not _TOKEN.fullmatch(token or ""):
        raise BusinessError("Formular invalid. Reîncărcați pagina.")
    if existing := _by_token(token):
        return existing, False
    if received_at is None:
        raise BusinessError("Completați data și ora recepției.")
    if received_at > utcnow():
        raise BusinessError("Data recepției nu poate fi în viitor.")
    delivery_note = _optional(delivery_note, "Număr aviz", 50)
    notes = _optional(notes, "Observații", 500)
    order_quantities = order_quantities or {}

    order = None
    if order_id is not None:
        order = orders.lock_order(order_id)
        if order.status == "cancelled":
            raise BusinessError("Comanda este anulată.")
        supplier_id = order.supplier_id
    else:
        if order_quantities:
            raise BusinessError("Liniile de comandă cer o comandă.")
        if supplier_id is None or db.session.get(Supplier, supplier_id) is None:
            raise BusinessError("Alegeți un furnizor.")

    # Cantitățile se calculează după blocarea comenzii, deci includ recepțiile salvate între timp.
    lines = (_order_lines(order, order_quantities) if order else []) + _extra_lines(extras)
    if not lines:
        raise BusinessError("Recepția trebuie să aibă cel puțin o cantitate.")

    receipt = Receipt(
        supplier_id=supplier_id, order_id=order_id, received_at=received_at,
        delivery_note=delivery_note, notes=notes, submit_token=token,
        created_by_id=actor.id, lines=lines,
    )
    db.session.add(receipt)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        if existing := _by_token(token):
            return existing, False
        raise

    for line in receipt.lines:
        if line.status == "accepted":
            _move(line, "receipt")
    if order:
        orders.refresh_status(order, order.lines)
        matching.recheck_order(order, actor)
    audit.record(
        "receipt_created", "receipt", receipt.id, user=actor,
        new={
            "supplier_id": supplier_id,
            "order_id": order_id,
            "received_at": received_at.isoformat(timespec="minutes"),
            "delivery_note": delivery_note,
            "lines": [_snapshot(line) for line in receipt.lines],
        },
    )
    db.session.commit()
    return receipt, True


# --- blocare ------------------------------------------------------------------


def _lock_receipts(receipt_ids):
    query = (
        db.select(Receipt)
        .where(Receipt.id.in_(receipt_ids))
        .order_by(Receipt.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {receipt.id: receipt for receipt in db.session.execute(query).scalars()}


def _lines_of(receipt_id):
    query = (
        db.select(ReceiptLine)
        .where(ReceiptLine.receipt_id == receipt_id)
        .order_by(ReceiptLine.id)
        .execution_options(populate_existing=True)
    )
    return list(db.session.execute(query).scalars())


def _lock_related_orders(receipt, lines):
    order_ids = {receipt.order_id} if receipt.order_id else set()
    line_ids = [line.order_line_id for line in lines if line.order_line_id]
    if line_ids:
        order_ids.update(db.session.execute(
            db.select(PurchaseOrderLine.order_id).where(PurchaseOrderLine.id.in_(line_ids))
        ).scalars())
    return [orders.lock_order(order_id) for order_id in sorted(order_ids)]


# --- decizii și anulare -------------------------------------------------------


def _check_not_paid(lines):
    """Refuză anularea dacă fără această recepție facturile aprobate ar depăși marfa primită.

    Se apelează după marcarea recepției ca anulată și cu comenzile blocate.
    """
    line_ids = [line.order_line_id for line in lines if line.status == "accepted" and line.order_line_id]
    if not line_ids:
        return
    db.session.flush()
    accepted = orders.accepted_quantities(line_ids)
    approved = matching.approved_quantities(line_ids)
    if any(quantity > accepted.get(line_id, ZERO) for line_id, quantity in approved.items()):
        db.session.rollback()
        raise BusinessError(
            "Recepția nu poate fi anulată: marfa este acoperită de o factură aprobată."
        )


def decide_line(actor, line_id, *, accept, reason, product_id=None):
    reason = _reason(reason)
    receipt_id = db.session.execute(
        db.select(ReceiptLine.receipt_id).where(ReceiptLine.id == line_id)
    ).scalar_one_or_none()
    if receipt_id is None:
        raise BusinessError("Linia nu există.")
    receipt = _lock_receipts([receipt_id])[receipt_id]
    lines = _lines_of(receipt_id)
    line = next(item for item in lines if item.id == line_id)
    if receipt.cancelled_at:
        raise BusinessError("Recepția este anulată.")
    if line.status != "pending":
        raise BusinessError("Pentru această linie s-a luat deja o decizie.")
    related = _lock_related_orders(receipt, [line])

    old = _snapshot(line)
    if line.product_id is None and product_id is not None:
        if db.session.get(Product, product_id) is None:
            raise BusinessError("Produsul ales nu există.")
        line.product_id = product_id
    if accept and line.product_id is None:
        raise BusinessError("Asociați un produs din catalog înainte de acceptare.")

    line.status = "accepted" if accept else "rejected"
    line.decision_reason = reason
    line.decided_by_id = actor.id
    line.decided_at = utcnow()
    if accept:
        _move(line, "receipt")
    for order in related:
        orders.refresh_status(order, order.lines)
        matching.recheck_order(order, actor)
    audit.record(
        "receipt_line_accepted" if accept else "receipt_line_rejected",
        "receipt_line", line.id, user=actor,
        old=old, new=_snapshot(line) | {"receipt_id": receipt_id, "reason": reason},
    )
    db.session.commit()
    return line


def cancel_receipt(actor, receipt_id, reason):
    reason = _reason(reason)
    receipt = _lock_receipts([receipt_id]).get(receipt_id)
    if receipt is None:
        raise BusinessError("Recepția nu există.")
    if receipt.cancelled_at:
        raise BusinessError("Recepția este deja anulată.")
    lines = _lines_of(receipt_id)
    related = _lock_related_orders(receipt, lines)

    receipt.cancelled_at = utcnow()
    receipt.cancelled_by_id = actor.id
    receipt.cancel_reason = reason
    _check_not_paid(lines)
    stock.check_not_consumed(lines)
    product_ids = sorted({line.product_id for line in lines if line.status == "accepted"})
    before = stock.levels(product_ids)
    for line in lines:
        if line.status == "accepted":
            _move(line, "receipt_cancel")
    for order in related:
        orders.refresh_status(order, order.lines)
        matching.recheck_order(order, actor)
    audit.record(
        "receipt_cancelled", "receipt", receipt.id, user=actor,
        old={"lines": [_snapshot(line) for line in lines]}, new={"reason": reason},
    )
    reached = stock.just_reached(product_ids, before)
    db.session.commit()
    stock_alerts.send_later(reached)
    return receipt


# --- regularizare -------------------------------------------------------------


def unordered_accepted_lines():
    """Marfă necomandată acceptată, încă nelegată de o comandă."""
    query = (
        db.select(ReceiptLine)
        .join(Receipt)
        .where(
            ReceiptLine.status == "accepted",
            ReceiptLine.order_line_id.is_(None),
            Receipt.cancelled_at.is_(None),
        )
        .options(
            selectinload(ReceiptLine.receipt).selectinload(Receipt.supplier),
            selectinload(ReceiptLine.product),
        )
        .order_by(Receipt.supplier_id, ReceiptLine.id)
    )
    return db.session.execute(query).scalars().all()


def create_regularization(actor, *, prices, currency):
    """prices: {id linie de recepție: preț unitar}. Creează o comandă deja primită."""
    if not prices:
        raise BusinessError("Alegeți cel puțin o linie și completați prețul.")
    if currency not in CURRENCIES:
        raise BusinessError("Moneda trebuie să fie RON sau EUR.")
    if any(price < 0 for price in prices.values()):
        raise BusinessError("Prețul trebuie să fie de la 0 în sus.")

    receipt_ids = db.session.execute(
        db.select(ReceiptLine.receipt_id).where(ReceiptLine.id.in_(prices))
    ).scalars().all()
    receipts = _lock_receipts(receipt_ids)
    lines = db.session.execute(
        db.select(ReceiptLine)
        .where(ReceiptLine.id.in_(prices))
        .order_by(ReceiptLine.id)
        .execution_options(populate_existing=True)
    ).scalars().all()

    if len(lines) != len(prices) or any(
        line.status != "accepted" or line.order_line_id or receipts[line.receipt_id].cancelled_at
        for line in lines
    ):
        raise BusinessError("Una dintre linii nu mai poate fi regularizată. Reîncărcați pagina.")
    supplier_ids = {receipts[line.receipt_id].supplier_id for line in lines}
    if len(supplier_ids) != 1:
        raise BusinessError("O comandă de regularizare are un singur furnizor.")

    today = local_today()
    order_lines = [
        PurchaseOrderLine(product_id=line.product_id, quantity=line.quantity, unit_price=prices[line.id])
        for line in lines
    ]
    order = PurchaseOrder(
        number=orders.next_number(today.year), supplier_id=supplier_ids.pop(),
        order_date=today, expected_date=today, currency=currency, status="received",
        created_by_id=actor.id, lines=order_lines,
    )
    db.session.add(order)
    db.session.flush()
    for line, order_line in zip(lines, order_lines):
        line.order_line_id = order_line.id
    audit.record(
        "regularization_created", "purchase_order", order.id, user=actor,
        new={
            "number": order.number,
            "currency": currency,
            "lines": [
                {
                    "receipt_line_id": line.id,
                    "order_line_id": line.order_line_id,
                    "quantity": f"{line.quantity:.3f}",
                    "unit_price": f"{prices[line.id]:.2f}",
                }
                for line in lines
            ],
        },
    )
    db.session.commit()
    return order


# --- citire -------------------------------------------------------------------


def pending_lines():
    query = (
        db.select(ReceiptLine)
        .join(Receipt)
        .where(ReceiptLine.status == "pending", Receipt.cancelled_at.is_(None))
        .options(
            selectinload(ReceiptLine.receipt).selectinload(Receipt.supplier),
            selectinload(ReceiptLine.product),
            selectinload(ReceiptLine.order_line).selectinload(PurchaseOrderLine.order),
        )
        .order_by(ReceiptLine.id)
    )
    return db.session.execute(query).scalars().all()


def has_pending_lines():
    """Există marfă care așteaptă decizia Achizițiilor? Aceeași condiție ca la pending_lines()."""
    query = (
        db.select(ReceiptLine.id)
        .join(Receipt)
        .where(ReceiptLine.status == "pending", Receipt.cancelled_at.is_(None))
        .limit(1)
    )
    return db.session.execute(query).first() is not None


def list_receipts(order_id=None):
    query = db.select(Receipt).options(
        selectinload(Receipt.supplier), selectinload(Receipt.order)
    ).order_by(Receipt.id.desc())
    if order_id is not None:
        query = query.where(Receipt.order_id == order_id)
    return db.session.execute(query).scalars().all()


def receipts_for_order(order_id):
    """Recepțiile comenzii, inclusiv cele legate prin regularizare."""
    linked = (
        db.select(ReceiptLine.receipt_id)
        .join(PurchaseOrderLine, ReceiptLine.order_line_id == PurchaseOrderLine.id)
        .where(PurchaseOrderLine.order_id == order_id)
    )
    query = (
        db.select(Receipt)
        .where(db.or_(Receipt.order_id == order_id, Receipt.id.in_(linked)))
        .options(selectinload(Receipt.supplier), selectinload(Receipt.order))
        .order_by(Receipt.id)
    )
    return db.session.execute(query).scalars().all()


def stock_levels():
    """[(produs, cantitate), ...] pentru produsele care au avut mișcări."""
    query = (
        db.select(Product, db.func.sum(StockMovement.quantity))
        .join(StockMovement, StockMovement.product_id == Product.id)
        .group_by(Product.id)
        .order_by(Product.name)
    )
    return db.session.execute(query).all()


# Vederea Depozitului: obiecte fără prețuri, ca acestea să nu poată ajunge în pagină.


@dataclass(frozen=True)
class WarehouseLine:
    id: int
    product: str
    unit: str
    ordered: Decimal
    accepted: Decimal
    remaining: Decimal
    closed: bool


@dataclass(frozen=True)
class WarehouseOrder:
    id: int
    number: str
    supplier: str
    expected_date: object
    lines: list


def warehouse_orders(order_id=None, *, statuses=("open", "partially_received")):
    """Comenzile deschise sau primite parțial, așa cum le vede Depozitul."""
    query = (
        db.select(PurchaseOrder)
        .where(PurchaseOrder.status.in_(statuses))
        .options(
            selectinload(PurchaseOrder.supplier),
            selectinload(PurchaseOrder.lines).selectinload(PurchaseOrderLine.product),
        )
        .order_by(PurchaseOrder.expected_date, PurchaseOrder.id)
    )
    if order_id is not None:
        query = query.where(PurchaseOrder.id == order_id)
    found = db.session.execute(query).scalars().all()
    accepted = orders.accepted_quantities([line.id for order in found for line in order.lines])
    return [
        WarehouseOrder(
            order.id, order.number, order.supplier.name, order.expected_date,
            [
                WarehouseLine(
                    line.id,
                    f"{line.product.sku} - {line.product.name}",
                    line.product.unit,
                    line.quantity,
                    accepted.get(line.id, ZERO),
                    ZERO if line.closed_reason else orders.remaining_quantity(line, accepted),
                    bool(line.closed_reason),
                )
                for line in order.lines
            ],
        )
        for order in found
    ]
