"""Role resolution, permissions and exam/script scoping.

Two authorisation worlds coexist during the migration:

* **Legacy users** (no ``memberships`` row) keep the original owner/admin
  behaviour. Existing deployments and the existing test suite continue to work.
* **Provisioned users** (created by an institution administrator, therefore
  having a membership) are governed by the target role matrix below. A
  provisioned teacher cannot create exams; an uploader cannot read marks; a
  student cannot read an exam at all.

The legacy bridge is explicit, not a fallback that can be reached by a
provisioned account. Production keeps self-registration disabled, so new
accounts are always provisioned with a membership.
"""

from __future__ import annotations

import uuid
from enum import StrEnum

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.enums import AssignmentRole, UserRole
from app.models.batch import BatchScript
from app.models.governance import ExamAssignment
from app.models.institution import Membership
from app.models.user import User


class Permission(StrEnum):
    EXAM_CREATE = "exam.create"
    EXAM_READ = "exam.read"
    EXAM_EDIT = "exam.edit"
    EXAM_LOCK = "exam.lock"
    PAPER_UPLOAD = "paper.upload"
    ASSIGN_STAFF = "exam.assign_staff"
    BATCH_CREATE = "batch.create"
    BATCH_READ = "batch.read"
    BATCH_UPLOAD = "batch.upload"
    BATCH_SUBMIT = "batch.submit"
    BATCH_RETRY = "batch.retry"
    MARKS_READ = "marks.read"
    REVIEW = "review.write"
    REVIEW_SUBMIT = "review.submit"
    PUBLISH = "publication.publish"
    REOPEN = "publication.reopen"
    AUDIT_READ = "audit.read"
    USER_MANAGE = "user.manage"
    SYSTEM_ADMIN = "system.admin"
    STUDENT_READ = "student.read"


_ROLE_PERMISSIONS: dict[UserRole, set[Permission]] = {
    UserRole.PLATFORM_OPERATOR: {Permission.SYSTEM_ADMIN, Permission.AUDIT_READ},
    UserRole.INSTITUTION_ADMIN: {
        Permission.USER_MANAGE,
        Permission.AUDIT_READ,
    },
    UserRole.EXAM_CELL: {
        Permission.EXAM_CREATE,
        Permission.EXAM_READ,
        Permission.EXAM_EDIT,
        Permission.EXAM_LOCK,
        Permission.PAPER_UPLOAD,
        Permission.ASSIGN_STAFF,
        Permission.BATCH_CREATE,
        Permission.BATCH_READ,
        Permission.BATCH_UPLOAD,
        Permission.BATCH_SUBMIT,
        Permission.BATCH_RETRY,
        Permission.MARKS_READ,
        Permission.PUBLISH,
        Permission.REOPEN,
        Permission.AUDIT_READ,
    },
    UserRole.UPLOADER: {
        Permission.EXAM_READ,
        Permission.BATCH_CREATE,
        Permission.BATCH_READ,
        Permission.BATCH_UPLOAD,
        Permission.BATCH_SUBMIT,
        Permission.BATCH_RETRY,
    },
    UserRole.TEACHER: {
        Permission.EXAM_READ,
        Permission.BATCH_READ,
        Permission.MARKS_READ,
        Permission.REVIEW,
        Permission.REVIEW_SUBMIT,
    },
    UserRole.CHIEF_EXAMINER: {
        Permission.EXAM_READ,
        Permission.BATCH_READ,
        Permission.MARKS_READ,
        Permission.REVIEW,
        Permission.REVIEW_SUBMIT,
        Permission.PUBLISH,
        Permission.REOPEN,
        Permission.AUDIT_READ,
    },
    UserRole.AUDITOR: {
        Permission.AUDIT_READ,
    },
    UserRole.STUDENT: {Permission.STUDENT_READ},
    # Legacy aliases. Only reachable when the account has no membership.
    UserRole.ADMIN: {
        Permission.EXAM_CREATE,
        Permission.EXAM_READ,
        Permission.EXAM_EDIT,
        Permission.EXAM_LOCK,
        Permission.PAPER_UPLOAD,
        Permission.ASSIGN_STAFF,
        Permission.BATCH_CREATE,
        Permission.BATCH_READ,
        Permission.BATCH_UPLOAD,
        Permission.BATCH_SUBMIT,
        Permission.BATCH_RETRY,
        Permission.MARKS_READ,
        Permission.REVIEW,
        Permission.REVIEW_SUBMIT,
        Permission.PUBLISH,
        Permission.REOPEN,
        Permission.AUDIT_READ,
        Permission.USER_MANAGE,
        Permission.SYSTEM_ADMIN,
    },
    UserRole.EVALUATOR: {
        Permission.EXAM_READ,
        Permission.BATCH_READ,
        Permission.MARKS_READ,
        Permission.REVIEW,
        Permission.REVIEW_SUBMIT,
    },
}


def normalize_legacy_role(role: UserRole) -> UserRole:
    if role == UserRole.EVALUATOR:
        return UserRole.TEACHER
    if role == UserRole.ADMIN:
        return UserRole.INSTITUTION_ADMIN
    return role


async def membership_for(db: AsyncSession, user: User) -> Membership | None:
    return (
        await db.execute(
            select(Membership).where(
                Membership.user_id == user.id, Membership.is_active.is_(True)
            )
        )
    ).scalar_one_or_none()


async def active_roles(db: AsyncSession, user: User) -> tuple[set[UserRole], bool]:
    """Return ``(roles, is_provisioned)``.

    ``is_provisioned`` is true when the user has an active membership. Legacy
    users have no membership and fall back to ``users.role``.
    """
    memberships = list(
        (
            await db.execute(
                select(Membership).where(
                    Membership.user_id == user.id, Membership.is_active.is_(True)
                )
            )
        )
        .scalars()
        .all()
    )
    if memberships:
        return {m.role for m in memberships}, True
    return {user.role}, False


def permissions_for(roles: set[UserRole]) -> set[Permission]:
    permissions: set[Permission] = set()
    for role in roles:
        permissions |= _ROLE_PERMISSIONS.get(role, set())
    return permissions


async def user_permissions(db: AsyncSession, user: User) -> tuple[set[Permission], bool]:
    roles, provisioned = await active_roles(db, user)
    return permissions_for(roles), provisioned


async def require_permission(
    db: AsyncSession, user: User, permission: Permission
) -> None:
    permissions, _ = await user_permissions(db, user)
    if permission not in permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to perform this action.",
        )


async def has_permission(db: AsyncSession, user: User, permission: Permission) -> bool:
    permissions, _ = await user_permissions(db, user)
    return permission in permissions


async def assignment_for(
    db: AsyncSession, exam_id: uuid.UUID, user: User
) -> ExamAssignment | None:
    return (
        await db.execute(
            select(ExamAssignment)
            .where(ExamAssignment.exam_id == exam_id, ExamAssignment.user_id == user.id)
            .order_by(ExamAssignment.created_at.asc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def assert_exam_access(
    db: AsyncSession,
    user: User,
    exam,
    *,
    permission: Permission,
    require_assignment: bool = False,
) -> None:
    """Raise 404/403 unless ``user`` may exercise ``permission`` on ``exam``.

    Out-of-scope reads are 404 so the API never confirms that another
    institution's or another teacher's script exists.
    """
    roles, provisioned = await active_roles(db, user)

    # Legacy compatibility exists only outside production. Production accounts
    # must be provisioned with a membership; an unprovisioned row is not a
    # back door into exam content.
    if not provisioned:
        if settings.is_production:
            raise _not_found("Examination not found.")
        if exam.owner_id == user.id or user.role == UserRole.ADMIN:
            return
        raise _not_found("Examination not found.")

    # Platform operators never receive examination content.
    if UserRole.PLATFORM_OPERATOR in roles:
        raise _not_found("Examination not found.")

    # Legacy exams without an institution are owner-only. A provisioned
    # institution role must not be able to read them by guessing the UUID.
    if exam.institution_id is None:
        raise _not_found("Examination not found.")
    if user.institution_id != exam.institution_id:
        raise _not_found("Examination not found.")

    assignment = await assignment_for(db, exam.id, user)
    permissions = permissions_for(roles)

    # Institution-wide authority. The legacy ADMIN role is the all-permissions
    # institution administrator; it is not the legacy unprovisioned bypass.
    if roles & {
        UserRole.ADMIN,
        UserRole.EXAM_CELL,
        UserRole.INSTITUTION_ADMIN,
        UserRole.AUDITOR,
    }:
        if permission not in permissions:
            raise _forbidden()
        if UserRole.AUDITOR in roles and permission not in {
            Permission.EXAM_READ,
            Permission.BATCH_READ,
            Permission.AUDIT_READ,
        }:
            raise _forbidden()
        return

    # Assignment-bound roles.
    if permission not in permissions:
        raise _forbidden()
    if assignment is None:
        raise _not_found("Examination not found.")

    if permission in {Permission.MARKS_READ, Permission.REVIEW, Permission.REVIEW_SUBMIT}:
        allowed = {AssignmentRole.TEACHER, AssignmentRole.CHIEF_EXAMINER}
    else:
        allowed = {
            AssignmentRole.UPLOADER,
            AssignmentRole.TEACHER,
            AssignmentRole.CHIEF_EXAMINER,
        }
    if assignment.role not in allowed:
        raise _not_found("Examination not found.")


async def assert_script_access(
    db: AsyncSession, user: User, script_id: uuid.UUID, *, permission: Permission
) -> BatchScript:
    script = (
        await db.execute(select(BatchScript).where(BatchScript.id == script_id))
    ).scalar_one_or_none()
    if script is None:
        raise _not_found("Script not found.")
    from app.models.exam import Exam

    exam_id = await _exam_id_for_script(db, script)
    exam = (await db.execute(select(Exam).where(Exam.id == exam_id))).scalar_one_or_none()
    if exam is None:
        raise _not_found("Script not found.")
    await assert_exam_access(db, user, exam, permission=permission, require_assignment=True)

    roles, _ = await active_roles(db, user)
    if (
        UserRole.TEACHER in roles
        and script.assigned_teacher_id is not None
        and script.assigned_teacher_id != user.id
        and UserRole.CHIEF_EXAMINER not in roles
    ):
        raise _not_found("Script not found.")
    return script


async def _exam_id_for_script(db: AsyncSession, script: BatchScript) -> uuid.UUID:
    from app.models.batch import ExamBatch

    row = (
        await db.execute(select(ExamBatch.exam_id).where(ExamBatch.id == script.batch_id))
    ).scalar_one_or_none()
    if row is None:
        raise _not_found("Script not found.")
    return row


def _not_found(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


def _forbidden() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You do not have permission to perform this action.",
    )
