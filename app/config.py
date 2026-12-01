"""Configurarea aplicației, citită din variabile de mediu (.env)."""

import os
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import make_url

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

TEST_DATABASE_NAME = "aprovizionare_test"


class ConfigError(RuntimeError):
    """Configurare lipsă sau invalidă."""


def _required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"Lipsește variabila {name}. Completați fișierul .env.")
    return value


def _decimal(name, default):
    raw = os.environ.get(name, "").strip() or default
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ConfigError(f"{name} trebuie să fie un număr zecimal.") from None
    if not value.is_finite() or value < 0:
        raise ConfigError(f"{name} trebuie să fie un număr zecimal pozitiv sau zero.")
    return value


def require_test_database(url):
    """Refuză orice altă bază decât cea de test, ca testele să nu șteargă date reale."""
    parsed = make_url(url)
    if parsed.get_backend_name() != "mysql" or parsed.database != TEST_DATABASE_NAME:
        raise ConfigError(
            f"Testele rulează doar pe baza MySQL '{TEST_DATABASE_NAME}'. "
            "Verificați TEST_DATABASE_URL."
        )
    return url


def _mail():
    env = os.environ.get
    backend = env("MAIL_BACKEND", "console").strip().lower() or "console"
    if backend not in ("console", "smtp"):
        raise ConfigError("MAIL_BACKEND trebuie să fie console sau smtp.")
    port = env("SMTP_PORT", "").strip() or "587"
    if not port.isdecimal():
        raise ConfigError("SMTP_PORT trebuie să fie un număr.")
    hours = env("DIGEST_INTERVAL_HOURS", "").strip() or "4"
    if not hours.isdecimal() or not 1 <= int(hours) <= 24:
        raise ConfigError("DIGEST_INTERVAL_HOURS trebuie să fie un număr între 1 și 24.")
    return {
        "MAIL_BACKEND": backend,
        "DIGEST_INTERVAL_HOURS": int(hours),
        "SMTP_HOST": env("SMTP_HOST", "").strip(),
        "SMTP_PORT": int(port),
        "SMTP_USER": env("SMTP_USER", "").strip(),
        "SMTP_PASSWORD": env("SMTP_PASSWORD", ""),
        "SMTP_TLS": env("SMTP_TLS", "true").strip().lower() in ("1", "true", "yes", "da"),
        "MAIL_FROM": env("MAIL_FROM", "").strip() or "aprovizionare@example.com",
        "APP_URL": env("APP_URL", "").strip() or "http://localhost:5000",
    }


def _common():
    return {
        "SECRET_KEY": _required("SECRET_KEY"),
        # READ COMMITTED: după ce o tranzacție obține o blocare, vede datele salvate între timp.
        # Cu REPEATABLE READ (implicit în MySQL) ar putea citi cantități vechi.
        "SQLALCHEMY_ENGINE_OPTIONS": {"pool_pre_ping": True, "isolation_level": "READ COMMITTED"},
        "SESSION_COOKIE_HTTPONLY": True,
        # Emailul imediat de stoc nu ține în loc cererea celui din depozit.
        "ALERTS_IN_BACKGROUND": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "PRICE_TOLERANCE": _decimal("PRICE_TOLERANCE", "0"),
    } | _mail()


def _development():
    return _common() | {"SQLALCHEMY_DATABASE_URI": _required("DATABASE_URL")}


def _testing():
    return _common() | {
        "TESTING": True,
        "ALERTS_IN_BACKGROUND": False,
        "MAIL_BACKEND": "console",
        "DIGEST_INTERVAL_HOURS": 4,
        "SQLALCHEMY_DATABASE_URI": require_test_database(_required("TEST_DATABASE_URL")),
    }


_CONFIGS = {"development": _development, "testing": _testing}


def load_config(name):
    if name not in _CONFIGS:
        raise ConfigError(f"Configurare necunoscută: {name}")
    return _CONFIGS[name]()
