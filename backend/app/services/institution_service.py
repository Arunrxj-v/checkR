"""Institution resolution and membership provisioning.

Legacy users are attached to a default institution on first write but are not
given a membership, preserving the owner-scoped compatibility path. Users
provisioned by an institution administrator receive an explicit membership and
are then governed by the strict role matrix.
"""

from __future__ import annotations

import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.enums import UserRole
from app.models.institution import Institution, Membership
from app.models.user import User


class InstitutionError(Exception):
    pass


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    return slug[:80] or "institution"


async def get_or_create_default(db: AsyncSession) -> Institution:
    slug = settings.default_institution_slug
    institution = (
        await db.execute(select(Institution).where(Institution.slug == slug))
    ).scalar_one_or_none()
    if institution is None:
        institution = Institution(
            name=settings.default_institution_name,
            slug=slug,
            is_active=True,
        )
        db.add(institution)
        await db.flush()
    return institution


async def ensure_user_institution(db: AsyncSession, user: User) -> Institution:
    if user.institution_id is not None:
        institution = await db.get(Institution, user.institution_id)
        if institution is not None:
            return institution
    institution = await get_or_create_default(db)
    user.institution_id = institution.id
    if not user.institution:
        user.institution = institution.name
    await db.flush()
    return institution


async def provision_user(
    db: AsyncSession,
    *,
    actor: User,
    email: str,
    full_name: str,
    hashed_password: str,
    role: UserRole,
    department: str | None = None,
    student_roll: str | None = None,
    institution_id: uuid.UUID | None = None,
) -> User:
    from app.services import auth_service

    existing = await auth_service.get_user_by_email(db, email)
    if existing is not None:
        raise InstitutionError("An account with this email already exists.")

    target_institution_id = institution_id or actor.institution_id
    if target_institution_id is None:
        institution = await ensure_user_institution(db, actor)
        target_institution_id = institution.id
    else:
        institution = await db.get(Institution, target_institution_id)
        if institution is None:
            raise InstitutionError("Institution not found.")

    user = User(
        email=email.lower().strip(),
        full_name=full_name.strip(),
        hashed_password=hashed_password,
        role=role,
        department=department,
        institution=institution.name,
        institution_id=institution.id,
        student_roll=student_roll,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    db.add(
        Membership(
            institution_id=institution.id,
            user_id=user.id,
            role=role,
            is_active=True,
        )
    )
    await db.flush()
    return user


async def set_membership_role(
    db: AsyncSession, *, user: User, role: UserRole, is_active: bool = True
) -> Membership:
    membership = (
        await db.execute(select(Membership).where(Membership.user_id == user.id))
    ).scalar_one_or_none()
    if membership is None:
        if user.institution_id is None:
            institution = await ensure_user_institution(db, user)
        else:
            institution = await db.get(Institution, user.institution_id)
            if institution is None:
                institution = await ensure_user_institution(db, user)
        membership = Membership(
            institution_id=institution.id,
            user_id=user.id,
            role=role,
            is_active=is_active,
        )
        db.add(membership)
    else:
        membership.role = role
        membership.is_active = is_active
    user.role = role
    await db.flush()
    return membership
