from datetime import date, datetime

from sqlalchemy import CheckConstraint, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..extensions import db


class NotificationLog(db.Model):
    """Un rând pe utilizator, zi și interval: același sumar nu pleacă de două ori într-un interval."""

    __tablename__ = "notification_log"
    __table_args__ = (
        UniqueConstraint("user_id", "digest_date", "slot", name="uq_notification_log_user_slot"),
        CheckConstraint("status IN ('sent','failed')", name="status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    digest_date: Mapped[date]
    # Al câtelea interval din zi (de exemplu, cu intervale de 4 ore: 0-5).
    slot: Mapped[int] = mapped_column(default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(10))
    sent_at: Mapped[datetime | None]
    error: Mapped[str | None] = mapped_column(String(500))
    content_summary: Mapped[str] = mapped_column(Text)
