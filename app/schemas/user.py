from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SPECIALTY_OPTIONS = Literal["ATT", "MID", "DEF", "GK"]


class UserMe(BaseModel):
    """User identity + app-specific profile data."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    is_guest: bool
    display_name: str | None = None
    avatar_url: str | None = None
    calculated_skill: float | None = None
    primary_specialty: SPECIALTY_OPTIONS | None = None
    secondary_specialty: SPECIALTY_OPTIONS | None = None
    is_admin: bool = False


class UserProfileUpdate(BaseModel):
    display_name: str | None = Field(None, min_length=1, max_length=160)

    primary_specialty: SPECIALTY_OPTIONS | None = None
    secondary_specialty: SPECIALTY_OPTIONS | None = None
