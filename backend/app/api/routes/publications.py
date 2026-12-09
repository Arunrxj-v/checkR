"""Publication, reopen and student result routes."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import CurrentUser, DbSession, require_exam_permission
from app.core.config import settings
from app.db.enums import PublicationStatus, UserRole
from app.models.exam import Exam
from app.schemas.governance import (
    PublicationOut,
    PublicationReadiness,
    PublishedResultOut,
    PublishRequest,
    ReopenRequest,
    RevaluationCreate,
    RevaluationOut,
)
from app.services import publication_service, rbac_service
from app.services.publication_service import PublicationError
from app.services.rbac_service import Permission

router = APIRouter(tags=["publication"])

ExamForPublish = Annotated[Exam, Depends(require_exam_permission(Permission.PUBLISH))]
ExamForReopen = Annotated[Exam, Depends(require_exam_permission(Permission.REOPEN))]
ExamForRead = Annotated[Exam, Depends(require_exam_permission(Permission.EXAM_READ))]


def _publication_out(
    exam: Exam, publication, readiness: dict
) -> PublicationOut:
    return PublicationOut(
        id=publication.id if publication else None,
        exam_id=exam.id,
        status=publication.status if publication else PublicationStatus.DRAFT,
        version=publication.version if publication else 0,
        published_at=publication.published_at if publication else None,
        reopened_at=publication.reopened_at if publication else None,
        reopen_reason=publication.reopen_reason if publication else None,
        readiness=PublicationReadiness.model_validate(readiness),
    )


@router.get("/exams/{exam_id}/publication", response_model=PublicationOut)
async def get_publication(exam: ExamForRead, db: DbSession) -> PublicationOut:
    publication = await publication_service.current_publication(db, exam.id)
    readiness = await publication_service.readiness(db, exam)
    return _publication_out(exam, publication, readiness)


@router.post("/exams/{exam_id}/publish", response_model=PublicationOut)
async def publish(
    exam: ExamForPublish,
    payload: PublishRequest,
    db: DbSession,
    user: CurrentUser,
) -> PublicationOut:
    try:
        publication = await publication_service.publish(
            db, exam=exam, actor=user, comment=payload.comment
        )
    except PublicationError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    readiness = await publication_service.readiness(db, exam)
    return _publication_out(exam, publication, readiness)


@router.post("/exams/{exam_id}/publication/reopen", response_model=PublicationOut)
async def reopen(
    exam: ExamForReopen,
    payload: ReopenRequest,
    db: DbSession,
    user: CurrentUser,
) -> PublicationOut:
    try:
        publication = await publication_service.reopen(
            db, exam=exam, actor=user, reason=payload.reason
        )
    except PublicationError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    readiness = await publication_service.readiness(db, exam)
    return _publication_out(exam, publication, readiness)


async def _require_student(db: DbSession, user: CurrentUser) -> None:
    roles, _ = await rbac_service.active_roles(db, user)
    if UserRole.STUDENT not in roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Student access only.",
        )


@router.get("/my/results", response_model=list[PublishedResultOut])
async def my_results(db: DbSession, user: CurrentUser) -> list[PublishedResultOut]:
    await _require_student(db, user)
    rows = await publication_service.published_results_for_student(db, user=user)
    return [
        PublishedResultOut(
            exam_id=exam.id,
            exam_title=exam.title,
            student_roll=result.student_roll,
            total_marks=float(result.total_marks),
            max_marks=float(result.max_marks),
            percentage=result.percentage,
            published_at=publication.published_at,
        )
        for result, publication, exam in rows
    ]


@router.get("/my/results/{exam_id}", response_model=PublishedResultOut)
async def my_result(
    exam_id: uuid.UUID, db: DbSession, user: CurrentUser
) -> PublishedResultOut:
    await _require_student(db, user)
    rows = await publication_service.published_results_for_student(
        db, user=user, exam_id=exam_id
    )
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Result not found.")
    result, publication, exam = rows[0]
    return PublishedResultOut(
        exam_id=exam.id,
        exam_title=exam.title,
        student_roll=result.student_roll,
        total_marks=float(result.total_marks),
        max_marks=float(result.max_marks),
        percentage=result.percentage,
        published_at=publication.published_at,
    )


@router.post(
    "/my/results/{exam_id}/revaluation",
    response_model=RevaluationOut,
    status_code=status.HTTP_201_CREATED,
)
async def request_revaluation(
    exam_id: uuid.UUID,
    payload: RevaluationCreate,
    db: DbSession,
    user: CurrentUser,
) -> RevaluationOut:
    await _require_student(db, user)
    try:
        record = await publication_service.request_revaluation(
            db,
            user=user,
            exam_id=exam_id,
            reason=payload.reason,
            window_days=settings.revaluation_window_days,
        )
    except PublicationError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return RevaluationOut(
        id=record.id,
        exam_id=record.exam_id,
        status=record.status.value,
        reason=record.reason,
        created_at=record.created_at,
    )
