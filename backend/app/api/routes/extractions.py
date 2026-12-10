"""Official-paper rubric extraction: start, review, apply and discard."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse

from app.api.deps import CurrentUser, DbSession, require_exam_permission
from app.models.exam import Exam
from app.schemas.extraction import (
    ApplyToNewExamOut,
    ExtractionApply,
    ExtractionStartOut,
    ExtractionUpdate,
    ExtractionValidation,
    RubricDraft,
    RubricExtractionOut,
    RubricReplacementPreflight,
)
from app.services import rubric_extraction_service
from app.services.rbac_service import Permission
from app.services.rubric_extraction_service import ExtractionError

router = APIRouter(tags=["rubric-extraction"])

ExamForExtraction = Annotated[
    Exam, Depends(require_exam_permission(Permission.EXAM_EDIT))
]


def _replacement_conflict(preflight: RubricReplacementPreflight) -> JSONResponse:
    actions = (
        preflight.blockers[0].actions
        if preflight.blockers
        else ["apply_to_new_exam"]
    )
    if preflight.scripts_with_evaluations or preflight.scripts_with_teacher_reviews:
        code = "rubric_replacement_has_evaluations"
        message = (
            "This exam has scripts with evaluations or teacher reviews. "
            "Replacing the rubric would invalidate them."
        )
    elif preflight.scripts_total:
        code = "rubric_replacement_has_scripts"
        if "delete_test_batch" in actions:
            message = (
                f"This exam has {preflight.scripts_total} script(s) attached. "
                "Remove a disposable test batch or apply the draft to a new exam."
            )
        else:
            message = (
                f"This exam has {preflight.scripts_total} script(s) attached. "
                "Apply the draft to a new exam; these scripts are not removable "
                "through test-batch deletion."
            )
    elif preflight.active_batches:
        code = "rubric_replacement_active_batch"
        message = "A batch is still active for this exam."
    else:
        code = "rubric_replacement_rubric_locked"
        message = "The rubric is locked; create a new version or apply to a new exam."
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={
            "error": {
                "code": code,
                "message": message,
                "scripts_total": preflight.scripts_total,
                "scripts_with_evaluations": preflight.scripts_with_evaluations,
                "scripts_with_teacher_reviews": preflight.scripts_with_teacher_reviews,
                "active_batches": preflight.active_batches,
                "actions": actions,
            }
        },
    )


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
        extraction_mode=extraction.extraction_mode,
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


@router.get(
    "/exams/{exam_id}/rubric-replacement-preflight",
    response_model=RubricReplacementPreflight,
)
async def rubric_replacement_preflight(
    exam: ExamForExtraction, db: DbSession
) -> RubricReplacementPreflight:
    """Explain whether the live rubric can be replaced or must be cloned."""
    return await rubric_extraction_service.rubric_replacement_preflight(db, exam=exam)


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
    preflight = await rubric_extraction_service.rubric_replacement_preflight(
        db, exam=exam
    )
    if not preflight.can_replace:
        return _replacement_conflict(preflight)
    try:
        await rubric_extraction_service.apply_extraction(
            db,
            extraction=extraction,
            actor=user,
            accept_warnings=payload.accept_warnings,
            replace_existing=payload.replace_existing,
        )
    except ExtractionError as exc:
        # A race can attach a script after the preflight. Re-check so the
        # caller still gets the structured, actionable 409 rather than a
        # generic error.
        preflight = await rubric_extraction_service.rubric_replacement_preflight(
            db, exam=exam
        )
        if not preflight.can_replace:
            return _replacement_conflict(preflight)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _out(extraction)


@router.post(
    "/exams/{exam_id}/extractions/{extraction_id}/apply-to-new-exam",
    response_model=ApplyToNewExamOut,
    status_code=status.HTTP_201_CREATED,
)
async def apply_to_new_exam(
    exam: ExamForExtraction,
    extraction_id: uuid.UUID,
    db: DbSession,
    user: CurrentUser,
) -> ApplyToNewExamOut:
    """Clone the staged draft into a clean draft exam with no scripts."""
    extraction = await rubric_extraction_service.get_extraction(
        db, extraction_id, exam_id=exam.id
    )
    if extraction is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Extraction not found."
        )
    try:
        new_exam = await rubric_extraction_service.apply_to_new_exam(
            db, extraction=extraction, actor=user
        )
    except ExtractionError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    draft = RubricDraft.model_validate(
        (extraction.parsed_json or {}).get("draft") or {}
    )
    return ApplyToNewExamOut(
        new_exam_id=new_exam.id,
        source_exam_id=exam.id,
        extraction_id=extraction.id,
        question_count=len(draft.questions),
        total_marks=float(new_exam.total_marks or 0),
    )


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
