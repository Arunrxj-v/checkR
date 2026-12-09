"""Official-paper rubric extraction: start, review, apply and discard."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import CurrentUser, DbSession, require_exam_permission
from app.models.exam import Exam
from app.schemas.extraction import (
    ExtractionApply,
    ExtractionStartOut,
    ExtractionUpdate,
    ExtractionValidation,
    RubricDraft,
    RubricExtractionOut,
)
from app.services import rubric_extraction_service
from app.services.rbac_service import Permission
from app.services.rubric_extraction_service import ExtractionError

router = APIRouter(tags=["rubric-extraction"])

ExamForExtraction = Annotated[
    Exam, Depends(require_exam_permission(Permission.EXAM_EDIT))
]


def _out(extraction) -> RubricExtractionOut:
    parsed = extraction.parsed_json or {}
    draft = None
    validation = None
    if parsed.get("draft"):
        try:
            draft = RubricDraft.model_validate(parsed["draft"])
        except Exception:
            draft = None
    if parsed.get("validation"):
        try:
            validation = ExtractionValidation.model_validate(parsed["validation"])
        except Exception:
            validation = None
    return RubricExtractionOut(
        id=extraction.id,
        exam_id=extraction.exam_id,
        status=extraction.status,
        provider=extraction.provider,
        model=extraction.model,
        prompt_version=extraction.prompt_version,
        confidence=extraction.confidence,
        warnings=list(extraction.warnings or []),
        error=extraction.error,
        draft=draft,
        validation=validation,
        created_at=extraction.created_at,
        applied_at=extraction.applied_at,
    )


@router.post(
    "/exams/{exam_id}/extractions",
    response_model=ExtractionStartOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_extraction(
    exam: ExamForExtraction, db: DbSession, user: CurrentUser
) -> ExtractionStartOut:
    try:
        extraction = await rubric_extraction_service.start_extraction(
            db, exam=exam, actor=user
        )
    except ExtractionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return ExtractionStartOut.model_validate(extraction)


@router.get(
    "/exams/{exam_id}/extractions",
    response_model=list[RubricExtractionOut],
)
async def list_extractions(exam: ExamForExtraction, db: DbSession) -> list[RubricExtractionOut]:
    rows = await rubric_extraction_service.list_extractions(db, exam.id)
    return [_out(row) for row in rows]


@router.get(
    "/exams/{exam_id}/extractions/{extraction_id}",
    response_model=RubricExtractionOut,
)
async def get_extraction(
    exam: ExamForExtraction, extraction_id: uuid.UUID, db: DbSession
) -> RubricExtractionOut:
    extraction = await rubric_extraction_service.get_extraction(
        db, extraction_id, exam_id=exam.id
    )
    if extraction is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Extraction not found."
        )
    return _out(extraction)


@router.patch(
    "/exams/{exam_id}/extractions/{extraction_id}",
    response_model=RubricExtractionOut,
)
async def update_extraction(
    exam: ExamForExtraction,
    extraction_id: uuid.UUID,
    payload: ExtractionUpdate,
    db: DbSession,
    user: CurrentUser,
) -> RubricExtractionOut:
    extraction = await rubric_extraction_service.get_extraction(
        db, extraction_id, exam_id=exam.id
    )
    if extraction is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Extraction not found."
        )
    try:
        await rubric_extraction_service.update_draft(
            db, extraction=extraction, draft=payload.draft, actor=user
        )
    except ExtractionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return _out(extraction)


@router.post(
    "/exams/{exam_id}/extractions/{extraction_id}/apply",
    response_model=RubricExtractionOut,
)
async def apply_extraction(
    exam: ExamForExtraction,
    extraction_id: uuid.UUID,
    payload: ExtractionApply,
    db: DbSession,
    user: CurrentUser,
) -> RubricExtractionOut:
    extraction = await rubric_extraction_service.get_extraction(
        db, extraction_id, exam_id=exam.id
    )
    if extraction is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Extraction not found."
        )
    try:
        await rubric_extraction_service.apply_extraction(
            db,
            extraction=extraction,
            actor=user,
            accept_warnings=payload.accept_warnings,
            replace_existing=payload.replace_existing,
        )
    except ExtractionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _out(extraction)


@router.post(
    "/exams/{exam_id}/extractions/{extraction_id}/discard",
    response_model=RubricExtractionOut,
)
async def discard_extraction(
    exam: ExamForExtraction,
    extraction_id: uuid.UUID,
    db: DbSession,
    user: CurrentUser,
) -> RubricExtractionOut:
    extraction = await rubric_extraction_service.get_extraction(
        db, extraction_id, exam_id=exam.id
    )
    if extraction is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Extraction not found."
        )
    try:
        await rubric_extraction_service.discard_extraction(
            db, extraction=extraction, actor=user
        )
    except ExtractionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return _out(extraction)
