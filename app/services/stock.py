"""Consum din stoc, protecția recepțiilor consumate și produsele ajunse la pragul de avertizare.

Orice scădere a stocului blochează întâi rândul produsului. Blocarea oprește și alte mișcări pe
același produs (cheia externă cere un lacăt pe rândul lui), deci stocul citit după ea e actual.

Marfa din recepții diferite e amestecată, așa că se presupune "primul intrat, primul ieșit":
ce a rămas în stoc este marfa cea mai nouă.
"""

import re
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased, selectinload

from ..extensions import db
from ..models import Consumption, Product, PurchaseOrder, PurchaseOrderLine, StockMovement
from . import audit, orders
from .errors import BusinessError
from .numbers import format_quantity

ZERO = Decimal("0")
_TOKEN = re.compile(r"[0-9a-f]{32}")


def _reason(text):
    text = (text or "").strip()
    if not text or len(text) > 255:
        raise BusinessError("Motivul este obligatoriu (maximum 255 de caractere).")
    return text


def _level(product_id):
    query = db.select(db.func.coalesce(db.func.sum(StockMovement.quantity), 0)).where(
        StockMovement.product_id == product_id
    )
    return db.session.execute(query).scalar_one()


def threshold(product):
    return product.min_stock if product.min_stock is not None else ZERO


def levels(product_ids):
    return {product_id: _level(product_id) for product_id in product_ids}


def just_reached(product_ids, before):
    """Produsele care erau peste prag (după before) și acum sunt la el sau sub el."""
    result = []
    for product_id in product_ids:
        limit = threshold(db.session.get(Product, product_id))
        if before[product_id] > limit >= _level(product_id):
            result.append(product_id)
    return result


def _alert(product_ids):
    from . import stock_alerts  # import local: stock_alerts folosește acest modul

    stock_alerts.send_later(product_ids)


def set_threshold(actor, product_id, value):
    """Pune sau scoate (value=None) pragul. Întoarce True dacă s-a schimbat."""
    if value is not None and value < 0:
        raise BusinessError("Pragul trebuie să fie de la 0 în sus.")
    product = _lock_product(product_id)
    if product is None:
        db.session.rollback()
        raise BusinessError("Produsul nu există.")
    old = product.min_stock
    if old == value:
        db.session.rollback()
        return False
    level = _level(product_id)
    was_low = level <= threshold(product)
    product.min_stock = value
    is_low = level <= threshold(product)
    audit.record(
        "stock_threshold_set", "product", product_id, user=actor,
        old={"min_stock": None if old is None else f"{old:.3f}"},
        new={"min_stock": None if value is None else f"{value:.3f}"},
    )
    db.session.commit()
    if is_low and not was_low:
        _alert([product_id])
    return True


def _lock_product(product_id):
    return db.session.get(Product, product_id, with_for_update=True, populate_existing=True)


def _by_token(token):
    return db.session.execute(
        db.select(Consumption).where(Consumption.submit_token == token)
    ).scalar_one_or_none()


def consume(actor, *, token, product_id, quantity, reason):
    """Întoarce (consumul, True) sau (consumul existent, False) la trimitere repetată."""
    if not _TOKEN.fullmatch(token or ""):
        raise BusinessError("Formular invalid. Reîncărcați pagina.")
    if existing := _by_token(token):
        return existing, False
    reason = _reason(reason)
    if quantity <= 0:
        raise BusinessError("Cantitatea trebuie să fie peste 0.")
    product = _lock_product(product_id) if product_id is not None else None
    if product is None:
        db.session.rollback()
        raise BusinessError("Alegeți un produs.")
    if existing := _by_token(token):  # salvat de o cerere simultană, cât am așteptat blocarea
        db.session.rollback()
        return existing, False
    available = _level(product.id)
    if quantity > available:
        message = f"Stoc insuficient: există {format_quantity(available)} {product.unit}."
        db.session.rollback()
        raise BusinessError(message)

    consumption = Consumption(
        product_id=product.id, quantity=quantity, reason=reason,
        submit_token=token, created_by_id=actor.id,
    )
    db.session.add(consumption)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        if existing := _by_token(token):
            return existing, False
        raise
    db.session.add(StockMovement(
        product_id=product.id, quantity=-quantity, type="consumption", consumption_id=consumption.id,
    ))
    audit.record(
        "stock_consumed", "consumption", consumption.id, user=actor,
        new={"product_id": product.id, "quantity": f"{quantity:.3f}", "reason": reason},
    )
    reached = just_reached([product.id], {product.id: available})
    db.session.commit()
    _alert(reached)
    return consumption, True


def cancel_consumption(actor, consumption_id, reason):
    reason = _reason(reason)
    consumption = db.session.get(
        Consumption, consumption_id, with_for_update=True, populate_existing=True
    )
    if consumption is None:
        raise BusinessError("Consumul nu există.")
    if consumption.cancelled_at:
        raise BusinessError("Consumul este deja anulat.")
    _lock_product(consumption.product_id)
    consumption.cancel(actor, reason)
    db.session.add(StockMovement(
        product_id=consumption.product_id, quantity=consumption.quantity,
        type="consumption_cancel", consumption_id=consumption.id,
    ))
    audit.record(
        "consumption_cancelled", "consumption", consumption.id, user=actor,
        old={"quantity": f"{consumption.quantity:.3f}"}, new={"reason": reason},
    )
    db.session.commit()
    return consumption


def check_not_consumed(receipt_lines):
    """Refuză anularea unei recepții din a cărei marfă s-a consumat.

    Se apelează înainte de mișcările inverse ale recepției.
    """
    accepted = [line for line in receipt_lines if line.status == "accepted"]
    for product_id in sorted({line.product_id for line in accepted}):
        _lock_product(product_id)
        first = db.session.execute(
            db.select(db.func.min(StockMovement.id)).where(
                StockMovement.type == "receipt",
                StockMovement.receipt_line_id.in_(
                    [line.id for line in accepted if line.product_id == product_id]
                ),
            )
        ).scalar_one()
        reversal = aliased(StockMovement)
        # Tot ce a intrat de la această recepție încoace și nu a fost anulat.
        newer = db.session.execute(
            db.select(db.func.coalesce(db.func.sum(StockMovement.quantity), 0)).where(
                StockMovement.product_id == product_id,
                StockMovement.type == "receipt",
                StockMovement.id >= first,
                StockMovement.receipt_line_id.not_in(
                    db.select(reversal.receipt_line_id).where(
                        reversal.type == "receipt_cancel", reversal.product_id == product_id
                    )
                ),
            )
        ).scalar_one()
        if newer > _level(product_id):
            db.session.rollback()
            raise BusinessError(
                "Recepția nu poate fi anulată: din marfa ei s-a consumat deja. "
                "Dacă un consum e greșit, anulați-l întâi."
            )


def list_consumptions():
    query = (
        db.select(Consumption)
        .options(
            selectinload(Consumption.product),
            selectinload(Consumption.created_by),
            selectinload(Consumption.cancelled_by),
        )
        .order_by(Consumption.id.desc())
    )
    return db.session.execute(query).scalars().all()


def ordered_quantities(product_ids):
    """{produs: cantitate comandată și încă nesosită}, din liniile deschise."""
    if not product_ids:
        return {}
    query = (
        db.select(PurchaseOrderLine)
        .join(PurchaseOrder)
        .where(
            PurchaseOrderLine.product_id.in_(product_ids),
            PurchaseOrderLine.closed_reason.is_(None),
            PurchaseOrder.status.in_(("open", "partially_received")),
        )
    )
    lines = db.session.execute(query).scalars().all()
    accepted = orders.accepted_quantities([line.id for line in lines])
    result = {}
    for line in lines:
        if rest := orders.remaining_quantity(line, accepted):
            result[line.product_id] = result.get(line.product_id, ZERO) + rest
    return result


def low_stock():
    """[(produs, stoc, cantitate comandată și nesosită), ...] la pragul de avertizare sau sub el."""
    total = db.func.sum(StockMovement.quantity)
    query = (
        db.select(Product, total)
        .join(StockMovement, StockMovement.product_id == Product.id)
        .group_by(Product.id)
        .having(total <= db.func.coalesce(db.func.max(Product.min_stock), 0))
        .order_by(Product.name)
    )
    found = db.session.execute(query).all()
    ordered = ordered_quantities([product.id for product, _ in found])
    return [(product, level, ordered.get(product.id, ZERO)) for product, level in found]


def has_unordered_low_stock():
    """Există un produs la limită pentru care nu e nimic comandat?"""
    return any(not ordered for _, _, ordered in low_stock())
