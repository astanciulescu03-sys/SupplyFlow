"""Furnizori și produse. Se creează și se editează; nu se șterg."""

import re

from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import Product, Supplier
from . import audit
from .errors import BusinessError
from .users import EMAIL_PATTERN


def _text(value, label, max_length):
    value = (value or "").strip()
    if not value or len(value) > max_length:
        raise BusinessError(f"{label}: câmp obligatoriu, maximum {max_length} caractere.")
    return value


def _save(actor, model, entity, item_id, values, duplicate_message):
    if item_id is None:
        item = model(**values)
        db.session.add(item)
        old = None
    else:
        item = db.session.get(model, item_id, with_for_update=True, populate_existing=True)
        if item is None:
            raise BusinessError("Înregistrarea nu există.")
        old = {key: getattr(item, key) for key in values}
        if old == values:
            db.session.rollback()
            return db.session.get(model, item_id)
        for key, value in values.items():
            setattr(item, key, value)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        raise BusinessError(duplicate_message) from None

    action = f"{entity}_created" if old is None else f"{entity}_updated"
    audit.record(action, entity, item.id, user=actor, old=old, new=values)
    db.session.commit()
    return item


def save_supplier(actor, supplier_id, *, name, tax_id, email):
    email = (email or "").strip().lower() or None
    if email and (len(email) > 255 or not re.match(EMAIL_PATTERN, email)):
        raise BusinessError("Adresa de email nu este validă.")
    values = {
        "name": _text(name, "Nume", 200),
        "tax_id": _text("".join((tax_id or "").split()).upper(), "Cod fiscal", 30),
        "email": email,
    }
    return _save(actor, Supplier, "supplier", supplier_id, values,
                 "Există deja un furnizor cu acest cod fiscal.")


def save_product(actor, product_id, *, sku, name, unit):
    values = {
        "sku": _text(sku, "Cod produs", 50),
        "name": _text(name, "Denumire", 200),
        "unit": _text(unit, "Unitate de măsură", 20),
    }
    return _save(actor, Product, "product", product_id, values,
                 "Există deja un produs cu acest cod.")


def all_suppliers():
    return db.session.execute(db.select(Supplier).order_by(Supplier.name)).scalars().all()


def all_products():
    return db.session.execute(db.select(Product).order_by(Product.name)).scalars().all()
