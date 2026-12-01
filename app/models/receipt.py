from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..extensions import db
from ..timeutils import utcnow
from .catalog import Product, Supplier
from .order import PurchaseOrder, PurchaseOrderLine
from .user import User

RECEIPT_LINE_STATUSES = {
    "accepted": "acceptată",
    "pending": "în așteptare",
    "rejected": "respinsă (retur)",
}

MOVEMENT_TYPES = ("receipt", "receipt_cancel", "consumption", "consumption_cancel")


class Receipt(db.Model):
    __tablename__ = "receipts"

    id: Mapped[int] = mapped_column(primary_key=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    received_at: Mapped[datetime]
    delivery_note: Mapped[str | None] = mapped_column(String(50))
    notes: Mapped[str | None] = mapped_column(String(500))
    # Același formular trimis de două ori are același cod, deci se salvează o singură dată.
    submit_token: Mapped[str] = mapped_column(String(32), unique=True)
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    cancelled_at: Mapped[datetime | None]
    cancelled_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    cancel_reason: Mapped[str | None] = mapped_column(String(255))

    supplier: Mapped[Supplier] = relationship()
    order: Mapped[PurchaseOrder | None] = relationship()
    created_by: Mapped[User] = relationship(foreign_keys=[created_by_id])
    cancelled_by: Mapped[User | None] = relationship(foreign_keys=[cancelled_by_id])
    lines: Mapped[list["ReceiptLine"]] = relationship(
        back_populates="receipt", order_by="ReceiptLine.id"
    )


class ReceiptLine(db.Model):
    __tablename__ = "receipt_lines"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity"),
        CheckConstraint("status IN ('accepted','pending','rejected')", name="status"),
        CheckConstraint("product_id IS NOT NULL OR description IS NOT NULL", name="identified"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    receipt_id: Mapped[int] = mapped_column(ForeignKey("receipts.id"), index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), index=True)
    description: Mapped[str | None] = mapped_column(String(255))
    order_line_id: Mapped[int | None] = mapped_column(
        ForeignKey("purchase_order_lines.id"), index=True
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    status: Mapped[str] = mapped_column(String(10), index=True)
    decision_reason: Mapped[str | None] = mapped_column(String(255))
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None]

    receipt: Mapped[Receipt] = relationship(back_populates="lines")
    product: Mapped[Product | None] = relationship()
    order_line: Mapped[PurchaseOrderLine | None] = relationship()
    decided_by: Mapped[User | None] = relationship()

    @property
    def status_label(self):
        return RECEIPT_LINE_STATUSES[self.status]

    @property
    def label(self):
        return f"{self.product.sku} - {self.product.name}" if self.product else self.description


class Consumption(db.Model):
    """Marfă scoasă din stoc de Depozit. Nu se șterge: se anulează."""

    __tablename__ = "consumptions"
    __table_args__ = (CheckConstraint("quantity > 0", name="quantity"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    reason: Mapped[str] = mapped_column(String(255))
    submit_token: Mapped[str] = mapped_column(String(32), unique=True)
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    cancelled_at: Mapped[datetime | None]
    cancelled_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    cancel_reason: Mapped[str | None] = mapped_column(String(255))

    product: Mapped[Product] = relationship()
    created_by: Mapped[User] = relationship(foreign_keys=[created_by_id])
    cancelled_by: Mapped[User | None] = relationship(foreign_keys=[cancelled_by_id])

    def cancel(self, actor, reason):
        self.cancelled_at = utcnow()
        self.cancelled_by_id = actor.id
        self.cancel_reason = reason


class StockMovement(db.Model):
    """Stocul unui produs este suma acestor rânduri; nu există alt câmp de stoc."""

    __tablename__ = "stock_movements"
    __table_args__ = (
        CheckConstraint(
            "type IN ('receipt','receipt_cancel','consumption','consumption_cancel')", name="type"
        ),
        # Fiecare mișcare vine ori dintr-o recepție, ori dintr-un consum.
        CheckConstraint("(receipt_line_id IS NULL) <> (consumption_id IS NULL)", name="source"),
        UniqueConstraint("consumption_id", "type"),
        # O linie de recepție intră în stoc cel mult o dată și iese cel mult o dată.
        UniqueConstraint("receipt_line_id", "type"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 3))  # cu semn
    type: Mapped[str] = mapped_column(String(20))
    receipt_line_id: Mapped[int | None] = mapped_column(ForeignKey("receipt_lines.id"))
    consumption_id: Mapped[int | None] = mapped_column(ForeignKey("consumptions.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
