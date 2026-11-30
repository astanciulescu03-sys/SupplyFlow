"""Ajutoare comune pentru citirea datelor din formulare."""

from datetime import date, datetime

from flask import abort

from ..extensions import db


def to_int(value):
    return int(value) if value and value.isascii() and value.isdecimal() else None


def to_date(value):
    try:
        return date.fromisoformat(value or "")
    except ValueError:
        return None


def to_datetime(value):
    """Valoarea unui câmp datetime-local, fără fus orar."""
    try:
        parsed = datetime.fromisoformat(value or "")
    except ValueError:
        return None
    return None if parsed.tzinfo else parsed


def get_or_404(model, item_id):
    return db.session.get(model, item_id) or abort(404)
