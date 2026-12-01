"""Citirea cantităților și prețurilor introduse de utilizator, direct în Decimal.

Se acceptă virgulă sau punct ca separator zecimal, fără separator de mii. Valorile cu prea
multe zecimale sunt refuzate, nu rotunjite pe ascuns.
"""

import re
from decimal import Decimal

from .errors import BusinessError

_QUANTITY = re.compile(r"[0-9]{1,9}([.,][0-9]{1,3})?")  # Numeric(12,3)
_PRICE = re.compile(r"[0-9]{1,10}([.,][0-9]{1,2})?")  # Numeric(12,2)
_VAT = re.compile(r"[0-9]{1,3}([.,][0-9]{1,2})?")  # Numeric(5,2)


def _parse(text, pattern, message):
    text = (text or "").strip()
    if not pattern.fullmatch(text):
        raise BusinessError(message)
    return Decimal(text.replace(",", "."))


def parse_threshold(text):
    """Pragul de avertizare: gol înseamnă fără prag (None), altfel un număr de la 0 în sus."""
    if not (text or "").strip():
        return None
    return _parse(text, _QUANTITY, "Pragul trebuie să fie un număr de la 0 în sus, cu cel mult 3 zecimale.")


def format_quantity(value):
    """Cantitate în format românesc, fără zerouri inutile: 50, 2,5."""
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


def format_money(value):
    return f"{value:.2f}".replace(".", ",")


def parse_quantity(text):
    message = "Cantitatea trebuie să fie un număr mai mare ca 0, cu cel mult 3 zecimale."
    value = _parse(text, _QUANTITY, message)
    if value <= 0:
        raise BusinessError(message)
    return value


def parse_money(text, label):
    return _parse(text, _PRICE, f"{label}: număr de la 0 în sus, cu cel mult 2 zecimale.")


def parse_vat_rate(text):
    message = "Cota de TVA trebuie să fie între 0 și 100, cu cel mult 2 zecimale."
    value = _parse(text, _VAT, message)
    if value > 100:
        raise BusinessError(message)
    return value


def parse_price(text):
    return _parse(text, _PRICE, "Prețul trebuie să fie un număr de la 0 în sus, cu cel mult 2 zecimale.")
