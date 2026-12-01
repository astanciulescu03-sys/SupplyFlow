"""Emailul imediat trimis Achizițiilor când un produs coboară la pragul de avertizare.

Se cheamă după commit. O eroare aici nu strică niciodată operația care a pornit-o. Sumarul periodic
(notifications.py) repetă apoi rândul cât timp problema rămâne.
"""

import logging
from threading import Thread

from flask import current_app

from ..extensions import db
from ..models import User
from . import audit, mail, stock
from .numbers import format_quantity

log = logging.getLogger(__name__)


def send_later(product_ids):
    """Trimite în fundal, ca cel care lucrează în depozit să nu aștepte serverul de email."""
    if not product_ids:
        return
    if not current_app.config["ALERTS_IN_BACKGROUND"]:
        _send_safely(product_ids)
        return
    app = current_app._get_current_object()

    def work():
        with app.app_context():
            _send_safely(product_ids)

    Thread(target=work, daemon=True).start()


def _send_safely(product_ids):
    try:
        send(product_ids)
    except Exception:
        db.session.rollback()
        log.exception("Avertizarea de stoc nu a putut fi trimisă pentru produsele %s", product_ids)


def describe(product, level):
    line = f"{product.sku} - {product.name}: stoc {format_quantity(level)} {product.unit}"
    if product.min_stock is not None:
        line += f", prag {format_quantity(product.min_stock)} {product.unit}"
    return line


def send(product_ids):
    # Se recitește: între timp se poate să fi fost comandat sau stocul să fi crescut.
    rows = [
        (product, level)
        for product, level, ordered in stock.low_stock()
        if product.id in product_ids and not ordered
    ]
    if not rows:
        return
    recipients = db.session.execute(
        db.select(User.id, User.name, User.email)
        .where(User.active, User.email_notifications, User.role == "purchasing")
        .order_by(User.id)
    ).all()
    lines = [f"  - {describe(product, level)}" for product, level in rows]
    skus = [product.sku for product, _ in rows]
    link = f"{current_app.config['APP_URL'].rstrip('/')}/achizitii/stoc"

    for user_id, name, email in recipients:
        body = "\n".join(
            [f"Bună, {name},", "", "Stocul a ajuns la limită și nu e nimic comandat:", *lines, f"  {link}"]
        ) + "\n"
        try:
            mail.send(email, "Aprovizionare: stoc la limită", body)
        except Exception:
            log.exception("Avertizarea de stoc nu a ajuns la utilizatorul %s", user_id)
            action = "stock_alert_failed"
        else:
            action = "stock_alert_sent"
        audit.record(action, "notification", None, new={"recipient_id": user_id, "products": skus})
        db.session.commit()
