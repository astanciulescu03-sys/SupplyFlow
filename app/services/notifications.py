"""Sumarul periodic pe email: ce întârzie și ce e blocat.

Emailurile nu conțin prețuri. Depozitul și adminul nu au nimic de primit.
Primesc doar conturile active pe care administratorul le-a bifat.
"""

import logging
from datetime import timedelta

from flask import current_app
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.orm import selectinload

from ..extensions import db
from ..models import Invoice, NotificationLog, User
from ..timeutils import local_today, to_local, utcnow
from ..workdays import is_working_day
from . import audit, invoices, mail, matching, orders, receiving, stock, stock_alerts
from .numbers import format_quantity

log = logging.getLogger(__name__)


def pending_rate_too_long(created_on, today):
    """True dacă au trecut mai mult de o zi lucrătoare de la ziua introducerii."""
    working_days, day = 0, created_on
    while day < today and working_days < 2:
        day += timedelta(days=1)
        working_days += is_working_day(day)
    return working_days > 1


def _overdue(today):
    return [
        f"{line.order.number}, {line.order.supplier.name}: {line.product.name}, "
        f"rest {format_quantity(rest)} {line.product.unit}, așteptat la {line.order.expected_date:%d.%m.%Y}"
        for line, rest in orders.overdue_lines(today)
    ]


def _pending_goods():
    return [
        f"Recepția #{line.receipt_id}, {line.receipt.supplier.name}: {line.label}, cantitate {format_quantity(line.quantity)}"
        for line in receiving.pending_lines()
    ]


def _low_stock():
    # Doar ce nu e deja comandat: după comandă, rândul se consideră rezolvat.
    return [
        f"{stock_alerts.describe(product, level)}, nimic comandat"
        for product, level, ordered in stock.low_stock()
        if not ordered
    ]


def _blocked_invoices():
    return [
        f"{invoice.number}, {invoice.supplier.name}: " + "; ".join(
            matching.ISSUE_LABELS[issue.type].lower() for issue in _unique_types(issues)
        )
        for invoice, issues in invoices.blocked_invoices()
    ]


def _unique_types(issues):
    # Doar tipul problemei: detaliile pot conține prețuri.
    return list({issue.type: issue for issue in issues}.values())


def _waiting_for_rate(today):
    query = (
        db.select(Invoice)
        .where(Invoice.status == "pending_rate")
        .options(selectinload(Invoice.supplier))
        .order_by(Invoice.id)
    )
    return [
        f"{invoice.number}, {invoice.supplier.name}: din {invoice.invoice_date:%d.%m.%Y}, fără curs"
        for invoice in db.session.execute(query).scalars()
        if pending_rate_too_long(to_local(invoice.created_at).date(), today)
    ]


def sections_by_role(today):
    """{rol: [(titlu, rânduri, cale în aplicație)]}, doar secțiunile care au ceva."""
    overdue = ("Linii de comandă întârziate", _overdue(today), "/achizitii/intarziate")
    pending = ("Marfă în așteptare de decizie", _pending_goods(), "/achizitii/in-asteptare")
    blocked = _blocked_invoices()
    waiting = ("Facturi fără curs de peste o zi lucrătoare", _waiting_for_rate(today), "/contabilitate/")
    low = ("Produse cu stoc la limită", _low_stock(), "/achizitii/stoc")
    result = {
        "purchasing": [overdue, pending, ("Facturi blocate", blocked, "/achizitii/facturi-blocate"), low],
        "accounting": [("Facturi blocate", blocked, "/contabilitate/"), waiting],
    }
    return {role: [item for item in sections if item[1]] for role, sections in result.items()}


def compose(user, sections, today):
    base = current_app.config["APP_URL"].rstrip("/")
    parts = [f"Bună, {user.name},", "", f"Situația la {today:%d.%m.%Y}:"]
    for title, rows, path in sections:
        parts += ["", f"{title} ({len(rows)})"] + [f"  - {row}" for row in rows] + [f"  {base}{path}"]
    subject = f"Aprovizionare: ce e întârziat sau blocat, {today:%d.%m.%Y}"
    return subject, "\n".join(parts) + "\n"


def _recipients():
    query = db.select(User).where(User.active, User.email_notifications).order_by(User.id)
    return db.session.execute(query).scalars().all()


def current_slot():
    """Intervalul din zi în care suntem, după ora din România."""
    return to_local(utcnow()).hour // current_app.config["DIGEST_INTERVAL_HOURS"]


def last_entries(user_ids):
    """{id utilizator: ultimul rând din jurnalul de trimiteri}."""
    result = {}
    for user_id in user_ids:
        query = (
            db.select(NotificationLog)
            .where(NotificationLog.user_id == user_id)
            .order_by(NotificationLog.digest_date.desc(), NotificationLog.slot.desc())
            .limit(1)
        )
        if entry := db.session.execute(query).scalar_one_or_none():
            result[user_id] = entry
    return result


def _claim(user_id, today, slot):
    """Rândul de jurnal al intervalului, blocat. O rulare simultană așteaptă aici până la commit."""
    statement = mysql_insert(NotificationLog).values(
        user_id=user_id, digest_date=today, slot=slot, status="failed", content_summary=""
    )
    db.session.execute(statement.on_duplicate_key_update(user_id=NotificationLog.user_id))
    return db.session.execute(
        db.select(NotificationLog)
        .where(
            NotificationLog.user_id == user_id,
            NotificationLog.digest_date == today,
            NotificationLog.slot == slot,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()


def send_digests(today=None, *, dry_run=False, slot=None, force=False, actor=None):
    """Întoarce {"sent": n, "skipped": n, "failed": n}.

    force trimite chiar dacă în intervalul curent s-a trimis deja (butonul "Trimite acum").
    """
    today = today or local_today()
    slot = current_slot() if slot is None else slot
    actor_id = actor.id if actor is not None else None
    sections = sections_by_role(today)
    messages = []
    for user in _recipients():
        if own := sections.get(user.role):
            summary = ", ".join(f"{title}: {len(rows)}" for title, rows, _ in own)
            messages.append((user.id, user.email, summary, compose(user, own, today)))
    db.session.rollback()  # închide citirea; fiecare destinatar are tranzacția lui

    counts = {"sent": 0, "skipped": 0, "failed": 0}
    for user_id, email, summary, (subject, body) in messages:
        if dry_run:
            mail.preview(email, subject, body)
            counts["skipped"] += 1
            continue
        try:
            entry = _claim(user_id, today, slot)
            if entry.status == "sent" and not force:
                db.session.rollback()
                counts["skipped"] += 1
                continue
            entry.content_summary = summary
            try:
                mail.send(email, subject, body)
            except Exception as error:  # eroarea la un destinatar nu îi oprește pe ceilalți
                log.exception("Sumarul nu a putut fi trimis utilizatorului %s", user_id)
                entry.status, entry.error, entry.sent_at = "failed", f"{type(error).__name__}: {error}"[:500], None
                counts["failed"] += 1
            else:
                entry.status, entry.error, entry.sent_at = "sent", None, utcnow()
                counts["sent"] += 1
            audit.record(
                f"digest_{entry.status}", "notification", entry.id,
                user=db.session.get(User, actor_id) if actor_id else None,
                new={"recipient_id": user_id, "date": today.isoformat(), "summary": summary},
            )
            db.session.commit()
        except Exception:
            db.session.rollback()
            log.exception("Eroare la sumarul utilizatorului %s", user_id)
            counts["failed"] += 1
    return counts
