"""Authentication schemas."""

from __future__ import annotations

import uuid
from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field, field_validator

from app.db.enums import UserRole
from app.schemas.common import ORMModel


def _valid_email(value: str) -> str:
    """Accept ordinary institution addresses, including reserved test TLDs.

    ``email-validator`` rejects ``.test``/``.invalid`` domains; the bootstrap
    credentials intentionally use ``@checkr.test``, so the API validates the
    basic shape itself rather than rejecting the mandated accounts.
    """
    value = value.strip()
    local, sep, domain = value.partition("@")
    if not sep or not local or not domain or "." not in domain or " " in value:
        raise ValueError("Enter a valid email address.")
    return value


Email = Annotated[str, AfterValidator(_valid_email)]


class RegisterRequest(ORMModel):
    email: Email
    full_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=8, max_length=128)
    department: str | None = Field(default=None, max_length=200)
    institution: str | None = Field(default=None, max_length=200)

    @field_validator("full_name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Full name must not be empty.")
        return v


class LoginRequest(ORMModel):
    email: Email
    password: str


class RefreshRequest(ORMModel):
    refresh_token: str


class TokenResponse(ORMModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut


class UserOut(ORMModel):
    id: uuid.UUID
    email: Email
    full_name: str
    role: UserRole
    department: str | None = None
    institution: str | None = None
    institution_id: uuid.UUID | None = None
    student_roll: str | None = None
    is_active: bool


class UserUpdate(ORMModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    department: str | None = Field(default=None, max_length=200)
    institution: str | None = Field(default=None, max_length=200)


class PasswordChange(ORMModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=128)


class AuthEnvironment(BaseModel):
    """Public sign-in configuration read by the SPA before anyone authenticates."""

    environment: str
    self_registration_enabled: bool = False


TokenResponse.model_rebuild()


class AdminUserCreate(ORMModel):
    email: Email
    full_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=8, max_length=128)
    role: UserRole
    department: str | None = Field(default=None, max_length=200)
    student_roll: str | None = Field(default=None, max_length=60)


class AdminUserUpdate(ORMModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    department: str | None = Field(default=None, max_length=200)
    student_roll: str | None = Field(default=None, max_length=60)
    role: UserRole | None = None
    is_active: bool | None = None
    reason: str | None = Field(default=None, min_length=3, max_length=2000)
