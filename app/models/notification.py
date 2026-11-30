from datetime import date, datetime

from sqlalchemy import CheckConstraint, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..extensions import db


class NotificationLog(db.Model):
    """Un rând pe utilizator și zi: garantează că sumarul nu se trimite de două ori."""

    __tablename__ = "notification_log"
    __table_args__ = (
        UniqueConstraint("user_id", "digest_date"),
        CheckConstraint("status IN ('sent','failed')", name="status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    digest_date: Mapped[date]
    status: Mapped[str] = mapped_column(String(10))
    sent_at: Mapped[datetime | None]
    error: Mapped[str | None] = mapped_column(String(500))
    content_summary: Mapped[str] = mapped_column(Text)
