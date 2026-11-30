from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..extensions import db
from ..timeutils import utcnow
from .catalog import Supplier
from .order import PurchaseOrder, PurchaseOrderLine
from .user import User

INVOICE_STATUSES = {
    "pending_rate": "așteaptă cursul",
    "blocked": "blocată",
    "ready": "gata de aprobare",
    "approved": "aprobată",
    "rejected": "respinsă",
    "cancelled": "ștearsă",
}

# Stările în care factura mai poate fi editată.
EDITABLE_STATUSES = ("pending_rate", "blocked", "ready")


class Invoice(db.Model):
    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("supplier_id", "number_key"),
        CheckConstraint(
            "status IN ('pending_rate','blocked','ready','approved','rejected','cancelled')",
            name="status",
        ),
        CheckConstraint("currency IN ('RON','EUR')", name="currency"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"))
    order_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    number: Mapped[str] = mapped_column(String(50))
    number_normalized: Mapped[str] = mapped_column(String(50))
    # Egal cu number_normalized cât timp factura există; gol după ștergere, ca numărul să se elibereze.
    number_key: Mapped[str | None] = mapped_column(String(50))
    invoice_date: Mapped[date]
    due_date: Mapped[date | None]
    currency: Mapped[str] = mapped_column(String(3))
    net_total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    vat_total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[str] = mapped_column(String(20), index=True)
    exchange_rate: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    rate_date: Mapped[date | None]
    rate_source: Mapped[str | None] = mapped_column(String(120))
    total_ron: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None]
    decision_reason: Mapped[str | None] = mapped_column(String(255))

    supplier: Mapped[Supplier] = relationship()
    order: Mapped[PurchaseOrder | None] = relationship()
    created_by: Mapped[User] = relationship(foreign_keys=[created_by_id])
    approved_by: Mapped[User | None] = relationship(foreign_keys=[approved_by_id])
    lines: Mapped[list["InvoiceLine"]] = relationship(
        cascade="all, delete-orphan", order_by="InvoiceLine.id"
    )

    @property
    def status_label(self):
        return INVOICE_STATUSES[self.status]


class InvoiceLine(db.Model):
    __tablename__ = "invoice_lines"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity"),
        CheckConstraint("unit_price >= 0", name="unit_price"),
        CheckConstraint("vat_rate >= 0 AND vat_rate <= 100", name="vat_rate"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    description: Mapped[str] = mapped_column(String(255))
    order_line_id: Mapped[int | None] = mapped_column(
        ForeignKey("purchase_order_lines.id"), index=True
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    vat_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2))

    order_line: Mapped[PurchaseOrderLine | None] = relationship()


class InvoiceIssue(db.Model):
    """O problemă găsită la verificare. Rămâne în istoric după rezolvare."""

    __tablename__ = "invoice_issues"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    type: Mapped[str] = mapped_column(String(20))
    details: Mapped[str] = mapped_column(String(500))
    can_override: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    resolved_at: Mapped[datetime | None]


class InvoiceCancelRequest(db.Model):
    """Cererea Contabilității de a șterge o factură greșită, decisă de administrator."""

    __tablename__ = "invoice_cancel_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    reason: Mapped[str] = mapped_column(String(255))
    requested_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    approved: Mapped[bool | None]  # gol cât timp cererea e deschisă
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None]

    invoice: Mapped[Invoice] = relationship()
    requested_by: Mapped[User] = relationship(foreign_keys=[requested_by_id])


class ExchangeRate(db.Model):
    """Cursuri deja citite de la BNR."""

    __tablename__ = "exchange_rates"
    __table_args__ = (UniqueConstraint("currency", "rate_date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    currency: Mapped[str] = mapped_column(String(3))
    rate_date: Mapped[date]
    value: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    source: Mapped[str] = mapped_column(String(120))
