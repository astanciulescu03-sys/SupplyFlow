from decimal import Decimal

from sqlalchemy import CheckConstraint, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from ..extensions import db


class Supplier(db.Model):
    __tablename__ = "suppliers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    tax_id: Mapped[str] = mapped_column(String(30), unique=True)
    email: Mapped[str | None] = mapped_column(String(255))


class Product(db.Model):
    __tablename__ = "products"
    __table_args__ = (CheckConstraint("min_stock >= 0", name="min_stock"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    unit: Mapped[str] = mapped_column(String(20))
    # Pragul de avertizare pus de Depozit. Fără prag, avertizarea e la stoc 0.
    min_stock: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
