from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, Float, ForeignKey, LargeBinary, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.game_template_subscription import GameTemplateSubscription
    from app.models.user_notification_preference import UserNotificationPreference


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    webauthn_user_handle: Mapped[str | None] = mapped_column(String, unique=True, index=True)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime)
    avatar_version: Mapped[str | None] = mapped_column(String)

    @property
    def has_passkey(self) -> bool:
        return bool(self.webauthn_user_handle)

    name: Mapped[str | None] = mapped_column(String)
    username: Mapped[str | None] = mapped_column(String)
    is_guest: Mapped[bool] = mapped_column(default=False, server_default="0")
    # Keep workbook identity stable when a player changes their name.
    historical_roster_name: Mapped[str | None] = mapped_column(
        String, unique=True, nullable=True, index=True
    )

    # ── App-specific fields (game data only) ──────────────────────────
    #: Overall skill (0–5 scale), derived from seed, peers and attributes.
    calculated_skill: Mapped[float | None] = mapped_column(Float, nullable=True)
    seed_skill: Mapped[float | None] = mapped_column(Float, nullable=True)
    pac: Mapped[float | None] = mapped_column(Float, nullable=True)
    dri: Mapped[float | None] = mapped_column(Float, nullable=True)
    sho_override: Mapped[float | None] = mapped_column(Float, nullable=True)
    pas_override: Mapped[float | None] = mapped_column(Float, nullable=True)
    def_override: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: Primary playing position: ATT, MID, DEF, GK
    primary_specialty: Mapped[str | None] = mapped_column(String, nullable=True)
    #: Secondary playing position: ATT, MID, DEF, GK
    secondary_specialty: Mapped[str | None] = mapped_column(String, nullable=True)
    is_admin: Mapped[bool] = mapped_column(default=False)

    @property
    def avatar_url(self) -> str | None:
        if self.avatar_version:
            return f"/api/users/{self.id}/avatar?v={self.avatar_version}"
        return None

    @property
    def display_name(self) -> str:
        return self.name or self.username or f"user-{self.id}"

    game_template_subscriptions: Mapped[list[GameTemplateSubscription]] = relationship(
        "GameTemplateSubscription",
        back_populates="user",
        cascade="all, delete-orphan",
    )
    notification_preferences: Mapped[list[UserNotificationPreference]] = relationship(
        "UserNotificationPreference",
        cascade="all, delete-orphan",
    )


class UserAvatar(Base):
    __tablename__ = "user_avatars"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    jpeg: Mapped[bytes] = mapped_column(LargeBinary)
