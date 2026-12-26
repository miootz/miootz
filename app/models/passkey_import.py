"""Private, durable records of credentials imported before native enrollment.

These records intentionally have no foreign key to a user or passkey.  Deleting
a user, deleting a passkey, or completing account recovery must not make an old
backup capable of restoring that credential on a later import.
"""

from sqlalchemy import Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AuthPasskeyImport(Base):
    __tablename__ = "auth_passkey_imports"

    credential_id: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    source_user_id: Mapped[str] = mapped_column(String, index=True)
    user_id: Mapped[int] = mapped_column(Integer)
    public_key_sha256: Mapped[str] = mapped_column(String(64))
    source_rp_id: Mapped[str] = mapped_column(String)
