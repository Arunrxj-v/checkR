"""Exam papers, rubric locking and staff assignments."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession, MarksExam, require_exam_permission
from app.db.enums import AssignmentRole, UserRole
from app.models.exam import Exam
from app.models.governance import ExamAssignment
from app.models.user import User
from app.schemas.governance import (
    AssignmentCreate,
    AssignmentOut,
    RubricVersionOut,
)
from app.services import audit_service, paper_service, rbac_service, rubric_service
from app.services.paper_service import PaperError
from app.services.rbac_service import Permission
from app.services.rubric_service import RubricError

router = APIRouter(tags=["exam-governance"])

ExamForRead = Annotated[Exam, Depends(require_exam_permission(Permission.EXAM_READ))]
ExamForEdit = Annotated[Exam, Depends(require_exam_permission(Permission.EXAM_EDIT))]
ExamForLock = Annotated[Exam, Depends(require_exam_permission(Permission.EXAM_LOCK))]
ExamForPaper = Annotated[Exam, Depends(require_exam_permission(Permission.PAPER_UPLOAD))]
ExamForAssign = Annotated[Exam, Depends(require_exam_permission(Permission.ASSIGN_STAFF))]


@router.post("/exams/{exam_id}/papers", status_code=status.HTTP_201_CREATED)
async def upload_paper(
    exam: ExamForPaper,
    db: DbSession,
    user: CurrentUser,
    kind: str = Query(pattern="^(question_paper|answer_key)$"),
    file: UploadFile = File(...),
) -> dict:
    data = await file.read()
    try:
        await paper_service.store_paper(
            db,
            exam=exam,
            actor=user,
            kind=kind,
            data=data,
            filename=file.filename or kind,
            content_type=file.content_type,
        )
    except PaperError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {
        "kind": kind,
        "filename": (
            exam.question_paper_filename if kind == "question_paper" else exam.answer_key_filename
        ),
        "size_bytes": len(data),
    }


@router.get("/exams/{exam_id}/papers")
async def paper_metadata(exam: MarksExam) -> dict:
    return {
        "question_paper": {
            "uploaded": bool(exam.question_paper_storage_key),
            "filename": exam.question_paper_filename,
        },
        "answer_key": {
            "uploaded": bool(exam.answer_key_storage_key),
            "filename": exam.answer_key_filename,
        },
    }


@router.get("/exams/{exam_id}/papers/{kind}")
async def download_paper(
    exam: MarksExam,
    kind: str,
) -> Response:
    try:
        data, content_type, filename = await paper_service.read_paper(exam, kind)
    except PaperError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    safe_filename = (
        filename.replace('"', "").replace("\r", " ").replace("\n", " ")[:200]
    )
    return Response(
        content=data,
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{safe_filename}"'},
    )


@router.post(
    "/exams/{exam_id}/rubric/lock",
    response_model=RubricVersionOut,
)
async def lock_rubric(
    exam: ExamForLock, db: DbSession, user: CurrentUser
) -> RubricVersionOut:
    full = await db.get(Exam, exam.id)
    # Load questions/criteria for validation and snapshotting.
    from app.services import exam_service

    full = await exam_service.get_exam(db, exam.id)
    try:
        version = await rubric_service.lock_rubric(db, exam=full, actor=user)
    except RubricError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return RubricVersionOut.model_validate(version)


@router.get(
    "/exams/{exam_id}/rubric/versions",
    response_model=list[RubricVersionOut],
)
async def rubric_versions(exam: ExamForRead, db: DbSession) -> list[RubricVersionOut]:
    rows = await rubric_service.list_versions(db, exam.id)
    return [RubricVersionOut.model_validate(row) for row in rows]


@router.post(
    "/exams/{exam_id}/rubric/new-version",
    response_model=RubricVersionOut,
    status_code=status.HTTP_201_CREATED,
)
async def new_rubric_version(
    exam: ExamForLock, db: DbSession, user: CurrentUser
) -> RubricVersionOut:
    from app.services import exam_service

    full = await exam_service.get_exam(db, exam.id)
    try:
        version = await rubric_service.create_new_version(db, exam=full, actor=user)
    except RubricError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return RubricVersionOut.model_validate(version)


@router.get("/exams/{exam_id}/assignments", response_model=list[AssignmentOut])
async def list_assignments(exam: ExamForRead, db: DbSession) -> list[AssignmentOut]:
    rows = (
        await db.execute(
            select(ExamAssignment, User)
            .join(User, User.id == ExamAssignment.user_id)
            .where(ExamAssignment.exam_id == exam.id)
            .order_by(ExamAssignment.created_at)
        )
    ).all()
    return [
        AssignmentOut(
            id=assignment.id,
            exam_id=assignment.exam_id,
            user_id=assignment.user_id,
            role=assignment.role,
            user_email=user.email,
            user_name=user.full_name,
            created_at=assignment.created_at,
        )
        for assignment, user in rows
    ]


@router.post(
    "/exams/{exam_id}/assignments",
    response_model=AssignmentOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_assignment(
    exam: ExamForAssign,
    payload: AssignmentCreate,
    db: DbSession,
    user: CurrentUser,
) -> AssignmentOut:
    target = await db.get(User, payload.user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    target_institution = target.institution_id or user.institution_id
    if target_institution != exam.institution_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    roles, _ = await rbac_service.active_roles(db, target)
    intended = {
        AssignmentRole.UPLOADER: {UserRole.UPLOADER},
        AssignmentRole.TEACHER: {UserRole.TEACHER, UserRole.EVALUATOR, UserRole.CHIEF_EXAMINER},
        AssignmentRole.CHIEF_EXAMINER: {UserRole.CHIEF_EXAMINER},
    }[payload.role]
    if not (roles & intended):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{target.email} does not hold the {payload.role.value} role.",
        )

    existing = (
        await db.execute(
            select(ExamAssignment).where(
                ExamAssignment.exam_id == exam.id,
                ExamAssignment.user_id == target.id,
                ExamAssignment.role == payload.role,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That user already has this assignment.",
        )
    assignment = ExamAssignment(
        exam_id=exam.id,
        user_id=target.id,
        role=payload.role,
        assigned_by_id=user.id,
    )
    db.add(assignment)
    await db.flush()
    await audit_service.record(
        db,
        action="exam.assignment.created",
        entity_type="exam_assignment",
        actor=user,
        entity_id=assignment.id,
        description=f"Assigned {target.email} as {payload.role.value}.",
        new_value={"exam_id": str(exam.id), "user_id": str(target.id), "role": payload.role.value},
        institution_id=exam.institution_id,
    )
    return AssignmentOut(
        id=assignment.id,
        exam_id=assignment.exam_id,
        user_id=assignment.user_id,
        role=assignment.role,
        user_email=target.email,
        user_name=target.full_name,
        created_at=assignment.created_at,
    )


@router.delete("/exams/{exam_id}/assignments/{assignment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_assignment(
    exam: ExamForAssign,
    assignment_id: uuid.UUID,
    db: DbSession,
    user: CurrentUser,
) -> Response:
    assignment = await db.get(ExamAssignment, assignment_id)
    if assignment is None or assignment.exam_id != exam.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Assignment not found.")
    await audit_service.record(
        db,
        action="exam.assignment.deleted",
        entity_type="exam_assignment",
        actor=user,
        entity_id=assignment.id,
        description="Removed an exam assignment.",
        old_value={"user_id": str(assignment.user_id), "role": assignment.role.value},
        institution_id=exam.institution_id,
    )
    await db.delete(assignment)
    await db.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/exams/{exam_id}/ai/pause")
async def pause_exam_ai(
    exam: ExamForEdit, db: DbSession, user: CurrentUser
) -> dict:
    if exam.ai_enabled:
        exam.ai_enabled = False
        await db.flush()
        await audit_service.record(
            db,
            action="exam.ai.paused",
            entity_type="exam",
            actor=user,
            entity_id=exam.id,
            description="Paused AI processing for this examination.",
            old_value={"ai_enabled": True},
            new_value={"ai_enabled": False},
            institution_id=exam.institution_id,
        )
    return {"exam_id": str(exam.id), "ai_enabled": exam.ai_enabled}


@router.post("/exams/{exam_id}/ai/resume")
async def resume_exam_ai(
    exam: ExamForEdit, db: DbSession, user: CurrentUser
) -> dict:
    if not exam.ai_enabled:
        exam.ai_enabled = True
        await db.flush()
        await audit_service.record(
            db,
            action="exam.ai.resumed",
            entity_type="exam",
            actor=user,
            entity_id=exam.id,
            description="Resumed AI processing for this examination.",
            old_value={"ai_enabled": False},
            new_value={"ai_enabled": True},
            institution_id=exam.institution_id,
        )
    return {"exam_id": str(exam.id), "ai_enabled": exam.ai_enabled}
