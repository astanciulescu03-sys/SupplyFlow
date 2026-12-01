"""Conturi: autentificare, creare, activare și resetarea parolei.

Parametrul actor este utilizatorul care face acțiunea; None înseamnă sistemul (comenzi CLI).
"""

import re

from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from ..extensions import db
from ..models import NOTIFIED_ROLES, ROLES, PasswordResetRequest, User
from ..timeutils import utcnow
from . import audit

PASSWORD_MIN_LENGTH = 5
PASSWORD_MAX_LENGTH = 128
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"

# Folosit când emailul nu există, ca răspunsul să dureze la fel.
_DUMMY_HASH = generate_password_hash("cont-inexistent")


class UserError(ValueError):
    """Eroare cu mesaj care poate fi arătat utilizatorului."""


def normalize_email(email):
    return (email or "").strip().lower()


def _check_password(password):
    if not PASSWORD_MIN_LENGTH <= len(password or "") <= PASSWORD_MAX_LENGTH:
        raise UserError(
            f"Parola trebuie să aibă între {PASSWORD_MIN_LENGTH} și {PASSWORD_MAX_LENGTH} caractere."
        )


def find_by_email(email, *, lock=False):
    query = db.select(User).where(User.email == normalize_email(email))
    if lock:
        query = query.with_for_update()
    return db.session.execute(query).scalar_one_or_none()


def _lock(*user_ids):
    """Blochează conturile în ordinea id-ului și le recitește cu date actuale."""
    query = (
        db.select(User)
        .where(User.id.in_(user_ids))
        .order_by(User.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {user.id: user for user in db.session.execute(query).scalars()}


def authenticate(email, password):
    """Întoarce utilizatorul sau None. Ambele rezultate intră în audit."""
    email = normalize_email(email)
    user = find_by_email(email)
    password_ok = check_password_hash(user.password_hash if user else _DUMMY_HASH, password or "")

    if user and user.active and password_ok:
        audit.record("login_success", "user", user.id, user=user)
        db.session.commit()
        return user

    audit.record("login_failed", "user", user.id if user else None, new={"email": email[:255]})
    db.session.commit()
    return None


def record_logout(user):
    audit.record("logout", "user", user.id, user=user)
    db.session.commit()


def create_user(actor, *, name, email, password, role):
    name = (name or "").strip()
    email = normalize_email(email)
    if not name or len(name) > 120:
        raise UserError("Numele este obligatoriu (maximum 120 de caractere).")
    if len(email) > 255 or not re.match(EMAIL_PATTERN, email):
        raise UserError("Adresa de email nu este validă.")
    if role not in ROLES:
        raise UserError("Rol necunoscut.")
    _check_password(password)

    user = User(name=name, email=email, role=role, password_hash=generate_password_hash(password))
    db.session.add(user)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        raise UserError("Există deja un cont cu acest email.") from None

    audit.record(
        "user_created", "user", user.id, user=actor,
        new={"name": name, "email": email, "role": role, "active": True},
    )
    db.session.commit()
    return user


def set_active(actor, user_id, active):
    if actor is not None and actor.id == user_id and not active:
        raise UserError("Nu vă puteți dezactiva propriul cont.")

    locked = _lock(user_id, *([actor.id] if actor is not None else []))
    # Doi administratori care se dezactivează simultan nu trebuie să rămână ambii fără acces.
    if actor is not None and not locked[actor.id].active:
        db.session.rollback()
        raise UserError("Contul dumneavoastră nu mai este activ.")
    user = locked.get(user_id)
    if user is None:
        db.session.rollback()
        raise UserError("Utilizatorul nu există.")
    if user.active == active:
        db.session.rollback()
        return user

    user.active = active
    audit.record(
        "user_activated" if active else "user_deactivated", "user", user.id, user=actor,
        old={"active": not active}, new={"active": active},
    )
    db.session.commit()
    return user


def change_email(actor, user_id, email):
    """Întoarce True dacă adresa s-a schimbat. Cu adresa nouă se face și autentificarea."""
    email = normalize_email(email)
    if len(email) > 255 or not re.match(EMAIL_PATTERN, email):
        raise UserError("Adresa de email nu este validă.")
    user = _lock(user_id).get(user_id)
    if user is None:
        db.session.rollback()
        raise UserError("Utilizatorul nu există.")
    old = user.email
    if old == email:
        db.session.rollback()
        return False
    user.email = email
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        raise UserError("Există deja un cont cu acest email.") from None
    audit.record("user_email_changed", "user", user.id, user=actor,
                 old={"email": old}, new={"email": email})
    db.session.commit()
    return True


def set_email_notifications(actor, enabled_ids):
    """Bifează conturile din enabled_ids și le debifează pe celelalte. Întoarce câte s-au schimbat.

    Se ating doar conturile active din rolurile care au ceva de primit.
    """
    query = (
        db.select(User)
        .where(User.role.in_(NOTIFIED_ROLES), User.active)
        .order_by(User.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    changed = 0
    for user in db.session.execute(query).scalars().all():
        wanted = user.id in enabled_ids
        if user.email_notifications == wanted:
            continue
        user.email_notifications = wanted
        changed += 1
        audit.record(
            "email_notifications_on" if wanted else "email_notifications_off", "user", user.id,
            user=actor, old={"email_notifications": not wanted}, new={"email_notifications": wanted},
        )
    db.session.commit()
    return changed


def _open_requests(user_id):
    query = db.select(PasswordResetRequest).where(
        PasswordResetRequest.user_id == user_id, PasswordResetRequest.resolved_at.is_(None)
    )
    return db.session.execute(query).scalars().all()


def request_password_reset(email, message):
    """Înregistrează cererea. Nu spune apelantului dacă emailul există.

    Se ignoră: email necunoscut, cont dezactivat sau cerere deja deschisă.
    """
    message = (message or "").strip()
    if not message or len(message) > 255:
        raise UserError("Scrieți un mesaj scurt (maximum 255 de caractere).")

    user = find_by_email(email, lock=True)
    if user is None or not user.active or _open_requests(user.id):
        db.session.rollback()
        return

    request = PasswordResetRequest(user_id=user.id, message=message)
    db.session.add(request)
    db.session.flush()
    audit.record(
        "password_reset_requested", "user", user.id,
        new={"email": user.email, "message": message},
    )
    db.session.commit()


def reset_password(actor, user_id, new_password):
    _check_password(new_password)
    user = _lock(user_id).get(user_id)
    if user is None:
        db.session.rollback()
        raise UserError("Utilizatorul nu există.")

    user.password_hash = generate_password_hash(new_password)
    user.session_version += 1
    closed = _open_requests(user.id)
    for request in closed:
        request.resolved_at = utcnow()
        request.resolved_by_id = actor.id if actor is not None else None

    audit.record("password_reset", "user", user.id, user=actor,
                 new={"closed_requests": [request.id for request in closed]})
    db.session.commit()
    return user


def pending_reset_requests():
    query = (
        db.select(PasswordResetRequest)
        .where(PasswordResetRequest.resolved_at.is_(None))
        .order_by(PasswordResetRequest.created_at)
    )
    return db.session.execute(query).scalars().all()
