"""Institution user provisioning and role management."""

from __future__ import annotations

import datetime as dt
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession, require_permissions
from app.core.security import hash_password, password_problems
from app.db.enums import UserRole
from app.models.user import User
from app.schemas.auth import AdminUserCreate, AdminUserUpdate, UserOut
from app.services import audit_service, institution_service
from app.services.institution_service import InstitutionError
from app.services.rbac_service import Permission

router = APIRouter(prefix="/admin", tags=["admin"])

_MANAGER = Depends(require_permissions(Permission.USER_MANAGE))

_FORBIDDEN_ROLES = {UserRole.PLATFORM_OPERATOR, UserRole.ADMIN, UserRole.EVALUATOR}


def _can_assign(actor: User, role: UserRole) -> bool:
    if role in _FORBIDDEN_ROLES:
        return False
    if actor.role == UserRole.ADMIN:
        # Legacy bootstrap administrator may create another institution admin.
        return True
    if role == UserRole.INSTITUTION_ADMIN:
        return False
    return True


@router.get("/users", response_model=list[UserOut])
async def list_users(
    db: DbSession,
    user: CurrentUser,
    _: None = _MANAGER,
) -> list[UserOut]:
    stmt = select(User).order_by(User.created_at.desc())
    if user.role != UserRole.ADMIN and user.institution_id is not None:
        stmt = stmt.where(User.institution_id == user.institution_id)
    rows = (await db.execute(stmt)).scalars().all()
    return [UserOut.model_validate(row) for row in rows]


@router.post("/users", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: AdminUserCreate,
    db: DbSession,
    user: CurrentUser,
    _: None = _MANAGER,
) -> UserOut:
    if not _can_assign(user, payload.role):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You cannot provision that role.",
        )
    problems = password_problems(payload.password)
    if problems:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=" ".join(problems)
        )
    try:
        created = await institution_service.provision_user(
            db,
            actor=user,
            email=str(payload.email),
            full_name=payload.full_name,
            hashed_password=hash_password(payload.password),
            role=payload.role,
            department=payload.department,
            student_roll=payload.student_roll,
        )
    except InstitutionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await audit_service.record(
        db,
        action="user.provisioned",
        entity_type="user",
        actor=user,
        entity_id=created.id,
        description=f"Provisioned {created.email} as {payload.role.value}.",
        new_value={"email": created.email, "role": payload.role.value},
        institution_id=created.institution_id,
    )
    return UserOut.model_validate(created)


@router.patch("/users/{user_id}", response_model=UserOut)
async def update_user(
    user_id: uuid.UUID,
    payload: AdminUserUpdate,
    db: DbSession,
    user: CurrentUser,
    _: None = _MANAGER,
) -> UserOut:
    target = await db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    if (
        user.role != UserRole.ADMIN
        and user.institution_id is not None
        and target.institution_id != user.institution_id
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    if target.role == UserRole.PLATFORM_OPERATOR and user.role != UserRole.PLATFORM_OPERATOR:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="User is protected.")

    old = {
        "role": target.role.value,
        "is_active": target.is_active,
        "student_roll": target.student_roll,
    }
    if payload.full_name is not None:
        target.full_name = payload.full_name.strip()
    if payload.department is not None:
        target.department = payload.department
    if payload.student_roll is not None:
        target.student_roll = payload.student_roll
    if payload.is_active is not None:
        target.is_active = payload.is_active
    if payload.role is not None:
        if not (payload.reason or "").strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A reason is required when changing a user's role.",
            )
        if not _can_assign(user, payload.role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You cannot assign that role.",
            )
        await institution_service.set_membership_role(
            db, user=target, role=payload.role, is_active=target.is_active
        )
        target.last_role_change_at = dt.datetime.now(dt.UTC)
    await db.flush()
    await audit_service.record(
        db,
        action="user.updated",
        entity_type="user",
        actor=user,
        entity_id=target.id,
        description="Updated an institution user.",
        old_value=old,
        new_value={
            "role": target.role.value,
            "is_active": target.is_active,
            "student_roll": target.student_roll,
        },
        reason=payload.reason,
        institution_id=target.institution_id,
    )
    return UserOut.model_validate(target)
