"""Date demonstrative: câte un exemplu pentru fiecare problemă. Doar pentru mediu demo.

Totul trece prin serviciile obișnuite, deci respectă regulile și apare în jurnalul de audit.
"""

from datetime import timedelta
from decimal import Decimal as D
from uuid import uuid4

from ..extensions import db
from ..models import Invoice, PurchaseOrder, Supplier
from ..timeutils import local_today, utcnow
from . import catalog, invoices, orders, receiving, users
from .errors import BusinessError

ACCOUNTS = [
    ("Admin Demo", "admin@demo.ro", "admin"),
    ("Ana Achiziții", "achizitii@demo.ro", "purchasing"),
    ("Dan Depozit", "depozit@demo.ro", "warehouse"),
    ("Corina Contabil", "contabil@demo.ro", "accounting"),
]


def _is_empty():
    return not any(
        db.session.execute(db.select(model.id).limit(1)).first()
        for model in (Supplier, PurchaseOrder, Invoice)
    )


def _accounts(password):
    result = {}
    for name, email, role in ACCOUNTS:
        user = users.find_by_email(email)
        if user is None:
            user = users.create_user(None, name=name, email=email, password=password, role=role)
        result[role] = user
    return result


def seed(password):
    """Creează conturile și datele demo. Refuză o bază care are deja date de lucru."""
    if not _is_empty():
        raise BusinessError("Baza de date are deja furnizori, comenzi sau facturi. "
                            "Datele demo se adaugă doar într-o bază goală.")
    people = _accounts(password)
    today = local_today()

    def ago(days):
        return today - timedelta(days=days)

    buyer = people["purchasing"]
    alfa = catalog.save_supplier(buyer, None, name="Alfa Feronerie SRL", tax_id="RO1001", email="").id
    euro = catalog.save_supplier(buyer, None, name="Euro Parts GmbH", tax_id="DE2002", email="").id
    screws = catalog.save_product(buyer, None, sku="SRB-4X40", name="Șurub 4x40, pachet 100 buc", unit="pachet").id
    paint = catalog.save_product(buyer, None, sku="VOP-ALB", name="Vopsea albă", unit="l").id
    bearing = catalog.save_product(buyer, None, sku="RUL-6204", name="Rulment 6204", unit="buc").id

    def order(supplier, currency, expected_days_ago, *lines):
        created = orders.create_order(
            people["purchasing"], supplier_id=supplier, order_date=ago(20),
            expected_date=ago(expected_days_ago), currency=currency,
            lines=[orders.LineData(product, D(quantity), D(price)) for product, quantity, price in lines],
        )
        return created.id, created.number, [line.id for line in created.lines]

    def receive(order_id, quantities, days_ago, extras=(), note=None):
        receiving.create_receipt(
            people["warehouse"], token=uuid4().hex, order_id=order_id,
            supplier_id=None if order_id else alfa, delivery_note=note,
            received_at=utcnow() - timedelta(days=days_ago, minutes=5),
            order_quantities={line: D(value) for line, value in quantities.items()},
            extras=extras,
        )

    def invoice(supplier, order_id, number, currency, days_ago, *lines):
        """lines: (linie de comandă, descriere, cantitate, preț), cu TVA 21%."""
        items = [
            invoices.LineData(description, D(quantity), D(price), D("21"), order_line_id=line)
            for line, description, quantity, price in lines
        ]
        net, vat, total = invoices.computed_totals(items)
        invoices.create_invoice(people["accounting"], invoices.InvoiceData(
            supplier, order_id, number, ago(days_ago), ago(days_ago - 30), currency,
            net, vat, total, items,
        ))

    # 1. Comandă întârziată: nu a sosit nimic.
    order(alfa, "RON", 5, (paint, "50", "32.50"))

    # 2. Livrare în tranșe, încă incompletă; o factură pentru mai mult decât a sosit (blocată).
    order_id, _, (screw_line, paint_line) = order(alfa, "RON", 2, (screws, "100", "18.00"), (paint, "20", "32.50"))
    receive(order_id, {screw_line: "40"}, 6, note="AV-101")
    receive(order_id, {screw_line: "30", paint_line: "20"}, 3, note="AV-117")
    invoice(alfa, order_id, "ALF-2001", "RON", 3, (screw_line, "Șurub 4x40", "100", "18.00"))
    # O factură care corespunde cu ce a sosit (gata de aprobare).
    invoice(alfa, order_id, "ALF-2002", "RON", 2, (paint_line, "Vopsea albă", "20", "32.50"))

    # 3. Surplus și marfă necomandată, în așteptarea deciziei Achizițiilor.
    surplus_order, _, (bearing_line,) = order(alfa, "RON", 1, (bearing, "10", "14.00"))
    receive(surplus_order, {bearing_line: "12"}, 1,
            extras=[receiving.ExtraLine(D("5"), description="Cutie cu garnituri, fără comandă")])

    # 4. Factură în EUR, cu preț diferit: se poate aproba doar cu excepție.
    euro_order, _, (euro_line,) = order(euro, "EUR", 4, (bearing, "200", "3.10"))
    receive(euro_order, {euro_line: "200"}, 4)
    invoice(euro, euro_order, "EP-88", "EUR", 4, (euro_line, "Bearing 6204", "200", "3.25"))
