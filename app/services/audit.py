"""Scrierea în jurnalul de audit.

record() doar adaugă rândul în sesiune. Commit-ul îl face serviciul care modifică datele,
deci modificarea și urma ei se salvează în aceeași tranzacție.
"""

from ..extensions import db
from ..models import AuditLog

_FORBIDDEN_KEYS = ("password", "parola", "hash")

# Acțiuni făcute de cineva care nu s-a autentificat (în rest, utilizator gol = sistem).
ANONYMOUS_ACTIONS = {"login_failed", "password_reset_requested"}

ACTION_LABELS = {
    "login_success": "autentificare reușită",
    "login_failed": "autentificare eșuată",
    "logout": "delogare",
    "user_created": "utilizator creat",
    "user_deactivated": "utilizator dezactivat",
    "user_activated": "utilizator reactivat",
    "password_reset_requested": "cerere de resetare parolă",
    "password_reset": "parolă resetată",
    "supplier_created": "furnizor creat",
    "supplier_updated": "furnizor modificat",
    "product_created": "produs creat",
    "product_updated": "produs modificat",
    "order_created": "comandă creată",
    "order_updated": "comandă modificată",
    "order_cancelled": "comandă anulată",
    "order_line_closed": "linie de comandă închisă",
    "order_line_reopened": "linie de comandă redeschisă",
    "receipt_created": "recepție înregistrată",
    "receipt_cancelled": "recepție anulată",
    "receipt_line_accepted": "marfă în așteptare acceptată",
    "receipt_line_rejected": "marfă în așteptare respinsă",
    "regularization_created": "comandă de regularizare creată",
    "stock_consumed": "consum din stoc",
    "consumption_cancelled": "consum anulat",
    "stock_threshold_set": "prag de avertizare schimbat",
    "stock_alert_sent": "avertizare de stoc trimisă",
    "stock_alert_failed": "avertizare de stoc eșuată",
    "invoice_created": "factură introdusă",
    "invoice_updated": "factură modificată",
    "invoice_duplicate_refused": "factură dublă refuzată",
    "invoice_rate_set": "curs adăugat pe factură",
    "invoice_cancel_requested": "cerere de ștergere factură",
    "invoice_cancel_approved": "factură ștearsă",
    "invoice_cancel_refused": "cerere de ștergere refuzată",
    "rates_imported": "cursuri BNR preluate",
    "invoice_checked": "factură verificată",
    "invoice_approved": "factură aprobată",
    "invoice_rejected": "factură respinsă",
    "user_email_changed": "adresă de email schimbată",
    "email_notifications_on": "notificări pe email activate",
    "email_notifications_off": "notificări pe email oprite",
    "digest_sent": "sumar trimis pe email",
    "digest_failed": "trimitere sumar eșuată",
}


def _check_no_secrets(values):
    if isinstance(values, dict):
        for key, value in values.items():
            if any(word in str(key).lower() for word in _FORBIDDEN_KEYS):
                raise ValueError(f"Câmpul '{key}' nu are voie în jurnalul de audit.")
            _check_no_secrets(value)
    elif isinstance(values, (list, tuple)):
        for value in values:
            _check_no_secrets(value)


def record(action, entity_type, entity_id=None, *, user=None, old=None, new=None):
    _check_no_secrets(old)
    _check_no_secrets(new)
    entry = AuditLog(
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        user_id=user.id if user is not None else None,
        old_values=old,
        new_values=new,
    )
    db.session.add(entry)
    return entry
