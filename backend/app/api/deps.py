"""Shared FastAPI dependencies: authentication, authorisation and lookups.

Legacy owner scoping is preserved for users without a membership. Provisioned
users are checked against the target permission matrix and exam assignments.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import TokenError, decode_token
from app.db.enums import UserRole
from app.db.session import get_db
from app.models.answer import Answer
from app.models.batch import BatchScript, ExamBatch
from app.models.exam import Exam
from app.models.submission import Submission
from app.models.user import User
from app.services import auth_service, rbac_service
from app.services.rbac_service import Permission

bearer_scheme = HTTPBearer(auto_error=False)

DbSession = Annotated[AsyncSession, Depends(get_db)]

_CREDENTIALS_EXCEPTION = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated.",
    headers={"WWW-Authenticate": "Bearer"},
)

_NOT_FOUND = "Examination not found."


async def get_current_user(
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> User:
    if credentials is None or not credentials.credentials:
        raise _CREDENTIALS_EXCEPTION
    try:
        payload = decode_token(credentials.credentials, expected_type="access")
    except TokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    try:
        user_id = uuid.UUID(payload["sub"])
    except (KeyError, ValueError) as exc:
        raise _CREDENTIALS_EXCEPTION from exc

    user = await auth_service.get_user_by_id(db, user_id)
    if user is None:
        raise _CREDENTIALS_EXCEPTION
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is inactive.")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_roles(*roles: UserRole):
    """Dependency factory enforcing that the caller holds one of ``roles``.

    Membership roles are checked first; legacy users fall back to their
    ``users.role``. This is retained for older endpoints; new code should use
    :func:`require_permissions`.
    """

    async def _guard(user: CurrentUser, db: DbSession) -> User:
        effective, _ = await rbac_service.active_roles(db, user)
        if not (effective & set(roles)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to perform this action.",
            )
        return user

    return _guard


def require_permissions(*required: Permission):
    """Dependency factory requiring every named permission."""

    async def _guard(user: CurrentUser, db: DbSession) -> User:
        granted, provisioned = await rbac_service.user_permissions(db, user)
        # Legacy accounts keep the pre-migration behaviour. Provisioned
        # accounts (membership present) are held to the target matrix.
        if not provisioned:
            if settings.is_production:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Your account has not been provisioned for this institution.",
                )
            return user
        for permission in required:
            if permission not in granted:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="You do not have permission to perform this action.",
                )
        return user

    return _guard


def require_exam_permission(permission: Permission):
    """Resolve and authorise an exam path parameter."""

    async def _dep(
        exam_id: uuid.UUID, db: DbSession, user: CurrentUser
    ) -> Exam:
        exam = await db.get(Exam, exam_id)
        if exam is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)
        await rbac_service.assert_exam_access(db, user, exam, permission=permission)
        return exam

    return _dep


async def get_owned_exam(exam_id: uuid.UUID, db: DbSession, user: CurrentUser) -> Exam:
    """Backwards-compatible alias used by older routes.

    The name is historical; access is now the RBAC-scoped read check.
    """
    exam = await db.get(Exam, exam_id)
    if exam is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)
    await rbac_service.assert_exam_access(db, user, exam, permission=Permission.EXAM_READ)
    return exam


#: Read-only exam access (metadata; no marks by itself).
OwnedExam = Annotated[Exam, Depends(require_exam_permission(Permission.EXAM_READ))]
#: Exam access for result/mark payloads.
MarksExam = Annotated[Exam, Depends(require_exam_permission(Permission.MARKS_READ))]


def require_batch_permission(permission: Permission):
    async def _dep(
        batch_id: uuid.UUID, db: DbSession, user: CurrentUser
    ) -> ExamBatch:
        batch = await db.get(ExamBatch, batch_id)
        if batch is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found.")
        exam = await db.get(Exam, batch.exam_id)
        if exam is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found.")
        await rbac_service.assert_exam_access(db, user, exam, permission=permission)
        return batch

    return _dep


BatchForRead = Annotated[
    ExamBatch, Depends(require_batch_permission(Permission.BATCH_READ))
]
BatchForUpload = Annotated[
    ExamBatch, Depends(require_batch_permission(Permission.BATCH_UPLOAD))
]
BatchForSubmit = Annotated[
    ExamBatch, Depends(require_batch_permission(Permission.BATCH_SUBMIT))
]
BatchForRetry = Annotated[
    ExamBatch, Depends(require_batch_permission(Permission.BATCH_RETRY))
]
#: Destructive test-batch deletion is exam-cell/admin only (EXAM_EDIT).
BatchForDelete = Annotated[
    ExamBatch, Depends(require_batch_permission(Permission.EXAM_EDIT))
]


async def _exam_for_submission(db: AsyncSession, submission: Submission) -> Exam | None:
    return await db.get(Exam, submission.exam_id)


async def _assert_submission_access(
    db: AsyncSession, user: User, submission: Submission, permission: Permission
) -> None:
    exam = await _exam_for_submission(db, submission)
    if exam is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found.")
    script = (
        await db.execute(select(BatchScript).where(BatchScript.submission_id == submission.id))
    ).scalar_one_or_none()
    if script is not None:
        await rbac_service.assert_script_access(db, user, script.id, permission=permission)
    else:
        await rbac_service.assert_exam_access(db, user, exam, permission=permission)


async def get_owned_submission(
    submission_id: uuid.UUID, db: DbSession, user: CurrentUser
) -> Submission:
    submission = await db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found.")
    await _assert_submission_access(db, user, submission, Permission.EXAM_READ)
    return submission


async def get_marks_submission(
    submission_id: uuid.UUID, db: DbSession, user: CurrentUser
) -> Submission:
    submission = await db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found.")
    await _assert_submission_access(db, user, submission, Permission.MARKS_READ)
    return submission


async def get_owned_answer(answer_id: uuid.UUID, db: DbSession, user: CurrentUser) -> Answer:
    answer = await db.get(Answer, answer_id)
    if answer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Answer not found.")
    submission = await db.get(Submission, answer.submission_id)
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Answer not found.")
    await _assert_submission_access(db, user, submission, Permission.MARKS_READ)
    return answer


async def get_review_answer(answer_id: uuid.UUID, db: DbSession, user: CurrentUser) -> Answer:
    answer = await db.get(Answer, answer_id)
    if answer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Answer not found.")
    submission = await db.get(Submission, answer.submission_id)
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Answer not found.")
    await _assert_submission_access(db, user, submission, Permission.REVIEW)
    return answer


OwnedSubmission = Annotated[Submission, Depends(get_owned_submission)]
MarksSubmission = Annotated[Submission, Depends(get_marks_submission)]
OwnedAnswer = Annotated[Answer, Depends(get_owned_answer)]
ReviewAnswer = Annotated[Answer, Depends(get_review_answer)]
