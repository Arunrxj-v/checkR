"""Upload batches, per-script mapping, progress and intake exceptions."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import select

from app.api.deps import (
    BatchForRead,
    BatchForRetry,
    BatchForSubmit,
    BatchForUpload,
    CurrentUser,
    DbSession,
    require_exam_permission,
)
from app.core.config import settings
from app.db.enums import ScriptStatus, UserRole
from app.models.batch import BatchScript, ExamBatch, ExceptionRecord
from app.models.exam import Exam
from app.models.user import User
from app.schemas.batch import (
    BatchCreate,
    BatchDetail,
    BatchOut,
    BatchProgress,
    BatchScriptOut,
    ExceptionOut,
    ExceptionResolve,
    ManifestEntry,
    ScriptUpdate,
)
from app.services import batch_service, rbac_service, submission_service
from app.services.batch_service import BatchError
from app.services.submission_service import UploadError

router = APIRouter(tags=["batches"])

ExamForBatchCreate = Annotated[
    Exam, Depends(require_exam_permission(rbac_service.Permission.BATCH_CREATE))
]


def _count_pages(data: bytes) -> int:
    if not data.startswith(b"%PDF-"):
        return 1
    try:
        import pymupdf as fitz

        with fitz.open(stream=data, filetype="pdf") as doc:
            return int(doc.page_count)
    except Exception as exc:  # malformed PDFs are rejected at submit time
        raise BatchError(f"Could not read the PDF page count: {exc}") from exc


async def _batch_scripts(db, batch: ExamBatch, user: User) -> list[BatchScript]:
    scripts = list(
        (
            await db.execute(
                select(BatchScript)
                .where(BatchScript.batch_id == batch.id)
                .order_by(BatchScript.sort_order, BatchScript.created_at)
            )
        )
        .scalars()
        .all()
    )
    roles, provisioned = await rbac_service.active_roles(db, user)
    if provisioned and roles == {UserRole.TEACHER}:
        scripts = [
            s
            for s in scripts
            if s.assigned_teacher_id is None or s.assigned_teacher_id == user.id
        ]
    return scripts


async def _detail(db, batch: ExamBatch, user: User) -> BatchDetail:
    scripts = await _batch_scripts(db, batch, user)
    script_ids = [s.id for s in scripts]
    exceptions = list(
        (
            await db.execute(
                select(ExceptionRecord)
                .where(ExceptionRecord.batch_id == batch.id)
                .order_by(ExceptionRecord.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    if len(script_ids) != len(
        (
            await db.execute(
                select(BatchScript.id).where(BatchScript.batch_id == batch.id)
            )
        ).all()
    ):
        exceptions = [e for e in exceptions if e.script_id in set(script_ids)]
    ready = sum(
        1
        for s in scripts
        if s.status
        in {
            ScriptStatus.READY_FOR_REVIEW,
            ScriptStatus.TEACHER_REVIEW,
            ScriptStatus.REVIEW_COMPLETE,
            ScriptStatus.RESULTS_READY,
            ScriptStatus.PUBLISHED,
        }
    )
    return BatchDetail(
        id=batch.id,
        exam_id=batch.exam_id,
        name=batch.name,
        status=batch.status,
        total_scripts=len(scripts),
        ready_scripts=ready,
        exception_scripts=sum(1 for s in scripts if s.status == ScriptStatus.EXCEPTION),
        submitted_at=batch.submitted_at,
        completed_at=batch.completed_at,
        created_at=batch.created_at,
        scripts=[
            BatchScriptOut(
                id=s.id,
                submission_id=s.submission_id,
                student_name=s.student_name,
                student_roll=s.student_roll,
                page_count=s.page_count,
                missing_pages=[int(x) for x in (s.missing_pages or [])],
                sort_order=s.sort_order,
                status=s.status,
                assigned_teacher_id=s.assigned_teacher_id,
                error_message=s.error_message,
                original_filename=s.original_filename,
            )
            for s in scripts
        ],
        exceptions=[
            ExceptionOut(
                id=e.id,
                batch_id=e.batch_id,
                script_id=e.script_id,
                stage=e.stage,
                code=e.code,
                message=e.message,
                severity=e.severity,
                status=e.status,
                resolution_note=e.resolution_note,
                created_at=e.created_at,
            )
            for e in exceptions
        ],
    )


@router.post(
    "/exams/{exam_id}/batches",
    response_model=BatchOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_batch(
    exam: ExamForBatchCreate,
    payload: BatchCreate,
    db: DbSession,
    user: CurrentUser,
    idempotency_key: str | None = None,
) -> BatchOut:
    try:
        batch = await batch_service.create_batch(
            db,
            exam=exam,
            actor=user,
            name=payload.name,
            idempotency_key=idempotency_key,
            session_id=payload.session_id,
        )
    except BatchError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    detail = await _detail(db, batch, user)
    return BatchOut(**detail.model_dump(exclude={"scripts", "exceptions"}))


@router.get("/exams/{exam_id}/batches", response_model=list[BatchOut])
async def list_batches(
    exam: Annotated[Exam, Depends(require_exam_permission(rbac_service.Permission.BATCH_READ))],
    db: DbSession,
    user: CurrentUser,
) -> list[BatchOut]:
    batches = await batch_service.list_batches(db, exam.id)
    out = []
    for batch in batches:
        detail = await _detail(db, batch, user)
        out.append(BatchOut(**detail.model_dump(exclude={"scripts", "exceptions"})))
    return out


@router.get("/batches/{batch_id}", response_model=BatchDetail)
async def get_batch(batch: BatchForRead, db: DbSession, user: CurrentUser) -> BatchDetail:
    return await _detail(db, batch, user)


@router.get("/batches/{batch_id}/progress", response_model=BatchProgress)
async def batch_progress(batch: BatchForRead, db: DbSession) -> BatchProgress:
    data = await batch_service.progress(db, batch)
    return BatchProgress.model_validate(data)


@router.post(
    "/batches/{batch_id}/scripts",
    response_model=BatchDetail,
    status_code=status.HTTP_201_CREATED,
)
async def upload_scripts(
    batch: BatchForUpload,
    db: DbSession,
    user: CurrentUser,
    files: list[UploadFile] = File(...),
    manifest: str | None = Form(default=None),
    student_name: str | None = Form(default=None),
    student_roll: str | None = Form(default=None),
) -> BatchDetail:
    if not files:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No files uploaded.")
    if len(files) > 100:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Upload at most 100 files at once."
        )

    entries: list[ManifestEntry] = []
    if manifest:
        try:
            raw = json.loads(manifest)
            if not isinstance(raw, list):
                raise ValueError("Manifest must be a JSON array.")
            entries = [ManifestEntry.model_validate(item) for item in raw]
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid manifest: {exc}",
            ) from exc
    by_filename = {entry.filename.rsplit("/", 1)[-1]: entry for entry in entries}
    single = len(files) == 1

    # Read and hash first so a duplicate or bad file does not create a
    # half-written batch.
    prepared: list[tuple[bytes, str, str | None, ManifestEntry | None]] = []
    seen_hashes: set[str] = set()
    for upload in files:
        data = await upload.read()
        filename = (upload.filename or "answer-sheet").rsplit("/", 1)[-1]
        digest = hashlib.sha256(data).hexdigest()
        if digest in seen_hashes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Duplicate file in this upload: {filename}.",
            )
        seen_hashes.add(digest)
        entry = by_filename.get(filename)
        prepared.append((data, filename, upload.content_type, entry))

    created = []
    for data, filename, content_type, entry in prepared:
        name = (
            entry.student_name
            if entry and entry.student_name is not None
            else (student_name if single else None)
        )
        roll = (
            entry.student_roll
            if entry and entry.student_roll is not None
            else (student_roll if single else None)
        )
        try:
            actual_pages = _count_pages(data)
            if actual_pages > settings.max_submission_pages:
                raise BatchError(
                    f"File has {actual_pages} pages; the limit is "
                    f"{settings.max_submission_pages}."
                )
            declared = entry.page_count if entry else None
            if declared is not None and declared != actual_pages:
                raise BatchError(
                    f"Manifest says {declared} page(s) but the file has {actual_pages}."
                )
            missing = [int(x) for x in (entry.missing_pages if entry else [])]
            if any(page < 1 or page > actual_pages for page in missing):
                raise BatchError("Missing-page numbers must be within the file's page range.")
            page_count = actual_pages
            submission = await submission_service.create_submission(
                db,
                exam=await db.get(Exam, batch.exam_id),
                actor=user,
                data=data,
                filename=filename,
                content_type=content_type,
                student_name=name,
                student_roll=roll,
                batch_id=batch.id,
                enqueue_jobs=False,
            )
            script = await batch_service.add_script(
                db,
                batch=batch,
                submission=submission,
                student_name=name,
                student_roll=roll,
                page_count=page_count,
                missing_pages=sorted(set(missing)),
                sha256=hashlib.sha256(data).hexdigest(),
                original_filename=filename,
            )
            created.append(script)
        except (UploadError, BatchError) as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=f"{filename}: {exc}"
            ) from exc
    await db.flush()
    return await _detail(db, batch, user)


@router.patch("/batches/{batch_id}/scripts/{script_id}", response_model=BatchDetail)
async def update_script(
    batch: BatchForUpload,
    script_id: uuid.UUID,
    payload: ScriptUpdate,
    db: DbSession,
    user: CurrentUser,
) -> BatchDetail:
    script = await db.get(BatchScript, script_id)
    if script is None or script.batch_id != batch.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Script not found.")
    try:
        await batch_service.update_script(
            db,
            script=script,
            student_name=payload.student_name,
            student_roll=payload.student_roll,
            page_count=payload.page_count,
            missing_pages=payload.missing_pages,
            sort_order=payload.sort_order,
            assigned_teacher_id=payload.assigned_teacher_id,
        )
    except BatchError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return await _detail(db, batch, user)


@router.delete("/batches/{batch_id}/scripts/{script_id}", response_model=BatchDetail)
async def delete_script(
    batch: BatchForUpload,
    script_id: uuid.UUID,
    db: DbSession,
    user: CurrentUser,
) -> BatchDetail:
    script = await db.get(BatchScript, script_id)
    if script is None or script.batch_id != batch.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Script not found.")
    try:
        await batch_service.delete_script(db, script=script, actor=user)
    except BatchError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return await _detail(db, batch, user)


@router.post("/batches/{batch_id}/submit", response_model=BatchDetail)
async def submit_batch(
    batch: BatchForSubmit, db: DbSession, user: CurrentUser
) -> BatchDetail:
    try:
        await batch_service.submit_batch(db, batch=batch, actor=user)
    except BatchError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return await _detail(db, batch, user)


@router.post("/batches/{batch_id}/scripts/{script_id}/retry", response_model=BatchDetail)
async def retry_script(
    batch: BatchForRetry,
    script_id: uuid.UUID,
    db: DbSession,
    user: CurrentUser,
) -> BatchDetail:
    script = await db.get(BatchScript, script_id)
    if script is None or script.batch_id != batch.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Script not found.")
    try:
        await batch_service.retry_script(db, script=script, actor=user)
    except BatchError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return await _detail(db, batch, user)


@router.get("/batches/{batch_id}/exceptions", response_model=list[ExceptionOut])
async def list_exceptions(
    batch: BatchForRead, db: DbSession, user: CurrentUser
) -> list[ExceptionOut]:
    scripts = await _batch_scripts(db, batch, user)
    ids = {s.id for s in scripts}
    rows = list(
        (
            await db.execute(
                select(ExceptionRecord)
                .where(ExceptionRecord.batch_id == batch.id)
                .order_by(ExceptionRecord.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    if len(ids) != len(
        (await db.execute(select(BatchScript.id).where(BatchScript.batch_id == batch.id))).all()
    ):
        rows = [e for e in rows if e.script_id in ids]
    return [ExceptionOut.model_validate(e) for e in rows]


@router.post(
    "/batches/{batch_id}/exceptions/{exception_id}/resolve",
    response_model=ExceptionOut,
)
async def resolve_exception(
    batch: BatchForRetry,
    exception_id: uuid.UUID,
    payload: ExceptionResolve,
    db: DbSession,
    user: CurrentUser,
) -> ExceptionOut:
    record = await db.get(ExceptionRecord, exception_id)
    if record is None or record.batch_id != batch.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exception not found.")
    await batch_service.resolve_exception(
        db, record=record, actor=user, note=payload.resolution_note
    )
    return ExceptionOut.model_validate(record)
