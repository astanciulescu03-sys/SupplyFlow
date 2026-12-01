"""Sesiuni, roluri și redirectări sigure."""

from functools import wraps
from urllib.parse import urlsplit

from flask import abort, request, url_for
from flask_login import current_user, login_required

from .extensions import db, login_manager
from .models import User

HOME_ENDPOINTS = {
    "purchasing": "purchasing.index",
    "warehouse": "warehouse.index",
    "accounting": "accounting.index",
    "admin": "admin.users_list",
}

# Singurele rute deschise fără autentificare. Orice altă rută o cere, chiar fără decorator.
PUBLIC_ENDPOINTS = frozenset({"static", "auth.login", "auth.forgot_password"})


def require_login():
    """Rulează înaintea fiecărei cereri. Rolurile le verifică în plus role_required."""
    # endpoint gol: adresă sau metodă inexistentă, deci răspunsul rămâne 404 sau 405.
    if request.endpoint is None or request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if not current_user.is_authenticated:
        return login_manager.unauthorized()
    return None


@login_manager.user_loader
def load_user(token):
    """Rulează la fiecare cerere: conturile dezactivate sau resetate își pierd sesiunea."""
    try:
        user_id, version = (int(part) for part in token.split(":"))
    except (AttributeError, ValueError):
        return None
    user = db.session.get(User, user_id)
    if user is None or not user.active or user.session_version != version:
        return None
    return user


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if current_user.role not in roles:
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    return decorator


def home_url(user):
    return url_for(HOME_ENDPOINTS[user.role])


def is_safe_next(target):
    """Acceptă doar căi din această aplicație, de forma /ceva."""
    if not target or not target.startswith("/") or target.startswith("//"):
        return False
    # Browserele tratează \ ca / și ignoră caractere de control.
    if "\\" in target or any(ord(char) < 32 for char in target):
        return False
    parts = urlsplit(target)
    return not parts.scheme and not parts.netloc
