from datetime import datetime

from flask_login import UserMixin
from sqlalchemy import CheckConstraint, ForeignKey, String, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..extensions import db
from ..timeutils import utcnow

ROLES = {
    "purchasing": "Achiziții",
    "warehouse": "Depozit",
    "accounting": "Contabilitate",
    "admin": "Administrator",
}

# Rolurile care au ceva de primit pe email. Depozitul și adminul nu au.
NOTIFIED_ROLES = ("purchasing", "accounting")


class User(UserMixin, db.Model):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('purchasing','warehouse','accounting','admin')", name="role"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20))
    active: Mapped[bool] = mapped_column(default=True)
    # Primește sumarul pe email doar dacă administratorul a bifat contul.
    email_notifications: Mapped[bool] = mapped_column(default=False, server_default=false())
    # Crește la resetarea parolei, ca sesiunile deja deschise să nu mai fie valabile.
    session_version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    @property
    def is_active(self):
        return self.active

    @property
    def role_label(self):
        return ROLES[self.role]

    def get_id(self):
        return f"{self.id}:{self.session_version}"


class PasswordResetRequest(db.Model):
    __tablename__ = "password_reset_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    message: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    resolved_at: Mapped[datetime | None]
    resolved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    user: Mapped[User] = relationship(foreign_keys=[user_id])
