"""Batch intake and per-script orchestration.

The existing processing pipeline remains the executor. This service adds the
batch envelope, per-script state, idempotent submission, exception isolation and
the derived batch state. It never fabricates progress: a script only advances
when a worker or an explicit user action records the transition.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import (
    BatchStatus,
    ExceptionStatus,
    JobStatus,
    JobType,
    RubricStatus,
    ScriptStatus,
    can_transition_batch,
    can_transition_script,
)
from app.models.answer import Answer, AnswerRegion, OCRResult
from app.models.batch import (
    BatchJob,
    BatchScript,
    ExamBatch,
    ExceptionRecord,
    ProcessingEvent,
)
from app.models.evaluation import Evaluation, EvaluationCriterion, TeacherReview
from app.models.exam import Exam
from app.models.governance import PublishedResult, RubricVersion
from app.models.job import ProcessingJob
from app.models.review import TeacherSubmission
from app.models.submission import Submission, SubmissionPage
from app.models.user import User
from app.services import audit_service, job_service

_TERMINAL = {
    ScriptStatus.READY_FOR_REVIEW,
    ScriptStatus.TEACHER_REVIEW,
    ScriptStatus.REVIEW_COMPLETE,
    ScriptStatus.RESULTS_READY,
    ScriptStatus.PUBLISHED,
    ScriptStatus.EXCEPTION,
}
_REVIEWED = {
    ScriptStatus.REVIEW_COMPLETE,
    ScriptStatus.RESULTS_READY,
    ScriptStatus.PUBLISHED,
}


class BatchError(Exception):
    pass


class BatchDeletionBlocked(Exception):
    """Structured refusal for a destructive batch deletion."""

    def __init__(self, code: str, message: str, details: dict) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


class BatchSubmitBlocked(Exception):
    """Structured 422 refusal for an incomplete draft batch."""

    def __init__(self, code: str, message: str, details: dict) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def get_batch(db: AsyncSession, batch_id: uuid.UUID) -> ExamBatch | None:
    return (
        await db.execute(select(ExamBatch).where(ExamBatch.id == batch_id))
    ).scalar_one_or_none()


async def list_batches(db: AsyncSession, exam_id: uuid.UUID) -> list[ExamBatch]:
    return list(
        (
            await db.execute(
                select(ExamBatch)
                .where(ExamBatch.exam_id == exam_id)
                .order_by(ExamBatch.created_at.desc())
            )
        )
        .scalars()
        .all()
    )


async def script_for_submission(
    db: AsyncSession, submission_id: uuid.UUID
) -> BatchScript | None:
    return (
        await db.execute(
            select(BatchScript).where(BatchScript.submission_id == submission_id)
        )
    ).scalar_one_or_none()


async def create_batch(
    db: AsyncSession,
    *,
    exam: Exam,
    actor: User,
    name: str,
    idempotency_key: str | None = None,
    session_id: uuid.UUID | None = None,
) -> ExamBatch:
    if exam.rubric_status != RubricStatus.LOCKED or exam.rubric_version <= 0:
        raise BatchError("Lock the examination rubric before creating a batch.")

    key = idempotency_key or f"batch:{uuid.uuid4()}"
    existing = (
        await db.execute(
            select(ExamBatch).where(
                ExamBatch.idempotency_key == key, ExamBatch.exam_id == exam.id
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    other = (
        await db.execute(
            select(ExamBatch).where(ExamBatch.idempotency_key == key)
        )
    ).scalar_one_or_none()
    if other is not None:
        raise BatchError("That idempotency key belongs to a different examination.")

    version = (
        await db.execute(
            select(RubricVersion).where(
                RubricVersion.exam_id == exam.id,
                RubricVersion.version == exam.rubric_version,
            )
        )
    ).scalar_one_or_none()

    batch = ExamBatch(
        institution_id=exam.institution_id,
        exam_id=exam.id,
        rubric_version_id=version.id if version else None,
        session_id=session_id,
        created_by_id=actor.id,
        name=name.strip()[:200],
        idempotency_key=key,
        status=BatchStatus.DRAFT,
    )
    db.add(batch)
    await db.flush()
    await audit_service.record(
        db,
        action="batch.created",
        entity_type="exam_batch",
        actor=actor,
        entity_id=batch.id,
        description=f"Created upload batch '{batch.name}'.",
        new_value={"exam_id": str(exam.id), "rubric_version": exam.rubric_version},
        institution_id=exam.institution_id,
    )
    return batch


async def add_script(
    db: AsyncSession,
    *,
    batch: ExamBatch,
    submission: Submission,
    student_name: str | None,
    student_roll: str | None,
    page_count: int,
    missing_pages: list[int] | None = None,
    sha256: str | None = None,
    original_filename: str | None = None,
    sort_order: int | None = None,
    assigned_teacher_id: uuid.UUID | None = None,
) -> BatchScript:
    if batch.status != BatchStatus.DRAFT:
        raise BatchError("Scripts can only be added while the batch is a draft.")

    if sha256 is not None:
        duplicate = (
            await db.execute(
                select(BatchScript).where(
                    BatchScript.batch_id == batch.id, BatchScript.sha256 == sha256
                )
            )
        ).scalar_one_or_none()
        if duplicate is not None:
            raise BatchError("The same file has already been added to this batch.")

    if student_roll:
        duplicate_roll = (
            await db.execute(
                select(BatchScript).where(
                    BatchScript.batch_id == batch.id,
                    BatchScript.student_roll == student_roll.strip(),
                )
            )
        ).scalar_one_or_none()
        if duplicate_roll is not None:
            raise BatchError(f"Roll number {student_roll} is already in this batch.")

    if sort_order is None:
        sort_order = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(BatchScript)
                    .where(BatchScript.batch_id == batch.id)
                )
            ).scalar_one()
        )

    script = BatchScript(
        batch_id=batch.id,
        submission_id=submission.id,
        student_name=(student_name or "").strip() or None,
        student_roll=(student_roll or "").strip() or None,
        page_count=max(0, page_count),
        missing_pages=list(missing_pages or []),
        sort_order=sort_order,
        status=ScriptStatus.DRAFT,
        original_filename=original_filename,
        sha256=sha256,
        assigned_teacher_id=assigned_teacher_id,
    )
    db.add(script)
    submission.batch_id = batch.id
    await db.flush()
    return script


async def update_script(
    db: AsyncSession,
    *,
    script: BatchScript,
    student_name: str | None,
    student_roll: str | None,
    page_count: int | None,
    missing_pages: list[int] | None,
    sort_order: int | None,
    assigned_teacher_id: uuid.UUID | None,
) -> BatchScript:
    batch = await get_batch(db, script.batch_id)
    if batch is None:
        raise BatchError("Batch not found.")
    if batch.status != BatchStatus.DRAFT:
        raise BatchError("Mapping can only be changed while the batch is a draft.")
    if student_roll and student_roll.strip() != script.student_roll:
        duplicate = (
            await db.execute(
                select(BatchScript).where(
                    BatchScript.batch_id == script.batch_id,
                    BatchScript.student_roll == student_roll.strip(),
                    BatchScript.id != script.id,
                )
            )
        ).scalar_one_or_none()
        if duplicate is not None:
            raise BatchError(f"Roll number {student_roll} is already in this batch.")
        script.student_roll = student_roll.strip()
    if student_name is not None:
        script.student_name = student_name.strip() or None
    if page_count is not None:
        script.page_count = page_count
    if missing_pages is not None:
        script.missing_pages = sorted({int(x) for x in missing_pages})
    if any(
        page < 1 or page > script.page_count for page in (script.missing_pages or [])
    ):
        raise BatchError("Missing-page numbers must be within the script's page range.")
    if sort_order is not None:
        script.sort_order = sort_order
    if assigned_teacher_id is not None:
        script.assigned_teacher_id = assigned_teacher_id
    await db.flush()
    return script


async def delete_script(db: AsyncSession, *, script: BatchScript, actor: User) -> None:
    batch = await get_batch(db, script.batch_id)
    if batch is None or batch.status != BatchStatus.DRAFT:
        raise BatchError("Scripts can only be removed while the batch is a draft.")
    await audit_service.record(
        db,
        action="batch.script.deleted",
        entity_type="batch_script",
        actor=actor,
        entity_id=script.id,
        description="Removed a script from a draft batch.",
    )
    submission = await db.get(Submission, script.submission_id)
    await db.delete(script)
    await db.flush()
    if submission is not None:
        await db.delete(submission)
        await db.flush()


async def delete_batch(
    db: AsyncSession, *, batch: ExamBatch, actor: User, reason: str | None
) -> dict:
    """Delete a disposable test batch and all of its dependent rows.

    Refuses when any script has an evaluation, teacher review, publication or
    active processing job. Storage objects are returned for best-effort
    deletion only after the database transaction commits.
    """
    batch_name = batch.name
    batch_exam_id = batch.exam_id
    batch_institution_id = batch.institution_id
    scripts = list(
        (
            await db.execute(select(BatchScript).where(BatchScript.batch_id == batch.id))
        )
        .scalars()
        .all()
    )
    submission_ids = {script.submission_id for script in scripts}
    submissions = list(
        (
            await db.execute(select(Submission).where(Submission.id.in_(submission_ids)))
        )
        .scalars()
        .all()
    ) if submission_ids else []
    answers = list(
        (
            await db.execute(select(Answer).where(Answer.submission_id.in_(submission_ids)))
        )
        .scalars()
        .all()
    ) if submission_ids else []
    answer_ids = {answer.id for answer in answers}
    pages = list(
        (
            await db.execute(
                select(SubmissionPage).where(
                    SubmissionPage.submission_id.in_(submission_ids)
                )
            )
        )
        .scalars()
        .all()
    ) if submission_ids else []
    page_ids = {page.id for page in pages}
    evaluations = list(
        (
            await db.execute(select(Evaluation).where(Evaluation.answer_id.in_(answer_ids)))
        )
        .scalars()
        .all()
    ) if answer_ids else []
    evaluation_ids = {evaluation.id for evaluation in evaluations}
    reviews = list(
        (
            await db.execute(
                select(TeacherReview).where(
                    or_(
                        TeacherReview.answer_id.in_(answer_ids),
                        TeacherReview.evaluation_id.in_(evaluation_ids),
                    )
                )
            )
        )
        .scalars()
        .all()
    ) if answer_ids or evaluation_ids else []
    teacher_submissions = list(
        (
            await db.execute(
                select(TeacherSubmission).where(
                    or_(
                        TeacherSubmission.script_id.in_({script.id for script in scripts}),
                        TeacherSubmission.submission_id.in_(submission_ids),
                    )
                )
            )
        )
        .scalars()
        .all()
    ) if scripts or submission_ids else []
    published = list(
        (
            await db.execute(
                select(PublishedResult).where(
                    PublishedResult.submission_id.in_(submission_ids)
                )
            )
        )
        .scalars()
        .all()
    ) if submission_ids else []
    active_jobs = list(
        (
            await db.execute(
                select(ProcessingJob).where(
                    or_(
                        ProcessingJob.batch_id == batch.id,
                        ProcessingJob.submission_id.in_(submission_ids),
                        ProcessingJob.batch_script_id.in_({script.id for script in scripts}),
                    ),
                    ProcessingJob.status.in_({JobStatus.PENDING, JobStatus.RUNNING}),
                )
            )
        )
        .scalars()
        .all()
    ) if scripts or submission_ids else []

    details = {
        "batch_id": str(batch.id),
        "exam_id": str(batch.exam_id),
        "scripts_total": len(scripts),
        "scripts_with_evaluations": len(evaluations),
        "scripts_with_teacher_reviews": len(reviews) + len(teacher_submissions),
        "active_jobs": len(active_jobs),
        "published_results": len(published),
    }
    if evaluations:
        raise BatchDeletionBlocked(
            "batch_has_evaluations",
            "This batch has AI evaluations. Archive/retain it instead; "
            "deletion is only for test or empty batches.",
            details,
        )
    if reviews or teacher_submissions:
        raise BatchDeletionBlocked(
            "batch_has_teacher_reviews",
            "This batch has teacher reviews. Archive/retain it instead; "
            "deletion is only for test or empty batches.",
            details,
        )
    if published:
        raise BatchDeletionBlocked(
            "batch_has_publications",
            "Published results depend on this batch. Reopen or archive it instead.",
            details,
        )
    if active_jobs:
        raise BatchDeletionBlocked(
            "batch_has_active_jobs",
            "This batch still has queued or running processing jobs. "
            "Wait for them to finish or fail before deleting it.",
            details,
        )

    storage_keys: list[str] = []
    for submission in submissions:
        if submission.original_storage_key:
            storage_keys.append(submission.original_storage_key)
    for page in pages:
        for key in (
            page.original_storage_key,
            page.processed_storage_key,
            page.thumbnail_storage_key,
        ):
            if key:
                storage_keys.append(key)
    storage_keys = list(dict.fromkeys(storage_keys))

    # FK-safe order. Ledgers (provider_usage) are retained and their optional
    # FKs are set null by the database; audit rows are never deleted.
    if answer_ids or evaluation_ids:
        await db.execute(
            delete(TeacherReview).where(
                or_(
                    TeacherReview.answer_id.in_(answer_ids),
                    TeacherReview.evaluation_id.in_(evaluation_ids),
                )
            )
        )
    if evaluation_ids:
        await db.execute(
            delete(EvaluationCriterion).where(
                EvaluationCriterion.evaluation_id.in_(evaluation_ids)
            )
        )
    if answer_ids:
        await db.execute(delete(Evaluation).where(Evaluation.answer_id.in_(answer_ids)))
        await db.execute(delete(AnswerRegion).where(AnswerRegion.answer_id.in_(answer_ids)))
    if page_ids:
        await db.execute(delete(OCRResult).where(OCRResult.page_id.in_(page_ids)))
        await db.execute(delete(AnswerRegion).where(AnswerRegion.page_id.in_(page_ids)))
    if submission_ids:
        await db.execute(delete(Answer).where(Answer.submission_id.in_(submission_ids)))
        await db.execute(
            delete(SubmissionPage).where(
                SubmissionPage.submission_id.in_(submission_ids)
            )
        )
        await db.execute(
            delete(TeacherSubmission).where(
                TeacherSubmission.submission_id.in_(submission_ids)
            )
        )
    if scripts:
        await db.execute(
            delete(ProcessingJob).where(
                or_(
                    ProcessingJob.batch_id == batch.id,
                    ProcessingJob.batch_script_id.in_({script.id for script in scripts}),
                    ProcessingJob.submission_id.in_(submission_ids),
                )
            )
        )
        await db.execute(
            delete(TeacherSubmission).where(
                TeacherSubmission.script_id.in_({script.id for script in scripts})
            )
        )
    await db.execute(delete(BatchJob).where(BatchJob.batch_id == batch.id))
    await db.execute(delete(ExceptionRecord).where(ExceptionRecord.batch_id == batch.id))
    await db.execute(delete(ProcessingEvent).where(ProcessingEvent.batch_id == batch.id))
    if scripts:
        await db.execute(delete(BatchScript).where(BatchScript.batch_id == batch.id))
    if submission_ids:
        await db.execute(delete(Submission).where(Submission.id.in_(submission_ids)))
    await db.execute(delete(ExamBatch).where(ExamBatch.id == batch.id))
    await db.flush()

    counts = {
        "scripts_deleted": len(scripts),
        "submissions_deleted": len(submissions),
        "pages_deleted": len(pages),
        "answers_deleted": len(answers),
        "evaluations_deleted": len(evaluations),
        "teacher_reviews_deleted": len(reviews) + len(teacher_submissions),
    }
    await audit_service.record(
        db,
        action="batch.deleted",
        entity_type="exam_batch",
        actor=actor,
        entity_id=batch.id,
        description=(
            f"Deleted test batch '{batch_name}' with {len(scripts)} script(s)."
        ),
        old_value={
            "batch_id": str(batch.id),
            "exam_id": str(batch_exam_id),
            **counts,
        },
        reason=reason,
        institution_id=batch_institution_id,
    )
    return {
        "batch_id": batch.id,
        "counts": counts,
        "storage_keys": storage_keys,
    }


async def submit_batch(
    db: AsyncSession, *, batch: ExamBatch, actor: User
) -> ExamBatch:
    if batch.status != BatchStatus.DRAFT:
        # Idempotent replay.
        return batch

    scripts = list(
        (
            await db.execute(
                select(BatchScript)
                .where(BatchScript.batch_id == batch.id)
                .order_by(BatchScript.sort_order)
            )
        )
        .scalars()
        .all()
    )
    if not scripts:
        raise BatchSubmitBlocked(
            "batch_has_no_scripts",
            "Add at least one script before submitting the batch.",
            {"scripts_total": 0},
        )

    mapping_problems: list[str] = []
    seen_rolls: set[str] = set()
    for script in scripts:
        if not script.student_roll:
            mapping_problems.append(
                f"{script.original_filename or script.id}: missing roll number."
            )
        elif script.student_roll in seen_rolls:
            mapping_problems.append(f"Duplicate roll number {script.student_roll}.")
        else:
            seen_rolls.add(script.student_roll)
        if script.page_count <= 0:
            mapping_problems.append(
                f"{script.student_roll or script.id}: page count must be at least 1."
            )
    if mapping_problems:
        unmapped = len(
            {
                script.id
                for script in scripts
                if not script.student_roll or script.page_count <= 0
            }
        )
        raise BatchSubmitBlocked(
            "batch_has_unmapped_scripts",
            "Map every script with a roll number and page count before submitting.",
            {
                "scripts_total": len(scripts),
                "unmapped_scripts": unmapped,
                "reasons": mapping_problems,
            },
        )

    exam = await db.get(Exam, batch.exam_id)
    if exam is None:
        raise BatchError("Examination not found.")
    rubric_problems: list[str] = []
    if exam.rubric_status != RubricStatus.LOCKED:
        rubric_problems.append("The examination rubric is no longer locked.")
    current_version = (
        await db.execute(
            select(RubricVersion).where(
                RubricVersion.exam_id == exam.id,
                RubricVersion.version == exam.rubric_version,
            )
        )
    ).scalar_one_or_none()
    if (
        batch.rubric_version_id is not None
        and current_version is not None
        and batch.rubric_version_id != current_version.id
    ):
        rubric_problems.append(
            "The rubric changed after this batch was created. Create a new batch "
            "under the locked version."
        )
    if rubric_problems:
        raise BatchSubmitBlocked(
            "batch_rubric_invalid",
            " ".join(rubric_problems),
            {"reasons": rubric_problems},
        )

    now = _now()
    batch.status = BatchStatus.SUBMITTED
    batch.submitted_at = now
    # If exactly one teacher is assigned to the exam, make the script
    # assignment explicit so another teacher cannot see it.
    from app.db.enums import AssignmentRole
    from app.models.governance import ExamAssignment

    teachers = list(
        (
            await db.execute(
                select(ExamAssignment).where(
                    ExamAssignment.exam_id == batch.exam_id,
                    ExamAssignment.role == AssignmentRole.TEACHER,
                )
            )
        ).scalars().all()
    )
    sole_teacher = teachers[0].user_id if len(teachers) == 1 else None
    for script in scripts:
        script.status = ScriptStatus.SUBMITTED
        if script.assigned_teacher_id is None and sole_teacher is not None:
            script.assigned_teacher_id = sole_teacher
    await db.flush()

    await record_event(
        db,
        batch_id=batch.id,
        script_id=None,
        stage="submit",
        from_status=BatchStatus.DRAFT.value,
        to_status=BatchStatus.SUBMITTED.value,
        actor_id=actor.id,
        detail={"scripts": len(scripts)},
    )

    # Enqueue the existing pipeline once per script. The ledger key makes a
    # replay harmless and prevents double-charging.
    for script in scripts:
        submission = await db.get(Submission, script.submission_id)
        if submission is None:
            await raise_exception(
                db,
                batch_id=batch.id,
                script_id=script.id,
                stage="submit",
                code="submission_missing",
                message="Submission record is missing.",
            )
            continue
        job = await job_service.enqueue(
            db,
            job_type=JobType.PROCESS_SUBMISSION,
            submission_id=submission.id,
            payload={
                "content_type": submission.original_content_type,
                "batch_id": str(batch.id),
                "batch_script_id": str(script.id),
            },
        )
        job.batch_id = batch.id
        job.batch_script_id = script.id
        db.add(
            BatchJob(
                batch_id=batch.id,
                script_id=script.id,
                stage="process",
                idempotency_key=f"batch:{batch.id}:script:{script.id}:process",
                processing_job_id=job.id,
                status="pending",
            )
        )
        await advance_script(
            db,
            script=script,
            target=ScriptStatus.INGESTING,
            stage="submit",
            detail={"job_id": str(job.id)},
        )
    await db.flush()
    await refresh_batch_state(db, batch=batch)
    await audit_service.record(
        db,
        action="batch.submitted",
        entity_type="exam_batch",
        actor=actor,
        entity_id=batch.id,
        description=f"Submitted batch '{batch.name}' with {len(scripts)} script(s).",
        new_value={"scripts": len(scripts)},
        institution_id=batch.institution_id,
    )
    await job_service.notify_pending()
    return batch


async def record_event(
    db: AsyncSession,
    *,
    batch_id: uuid.UUID,
    script_id: uuid.UUID | None,
    stage: str,
    from_status: str | None,
    to_status: str | None,
    detail: dict | None = None,
    actor_id: uuid.UUID | None = None,
) -> ProcessingEvent:
    event = ProcessingEvent(
        batch_id=batch_id,
        script_id=script_id,
        stage=stage,
        from_status=from_status,
        to_status=to_status,
        detail=detail or {},
        actor_id=actor_id,
    )
    db.add(event)
    await db.flush()
    return event


async def advance_script(
    db: AsyncSession,
    *,
    script: BatchScript,
    target: ScriptStatus,
    stage: str,
    detail: dict | None = None,
    actor_id: uuid.UUID | None = None,
) -> bool:
    if script.status == target:
        return False
    if not can_transition_script(script.status, target):
        return False
    previous = script.status
    script.status = target
    await db.flush()
    await record_event(
        db,
        batch_id=script.batch_id,
        script_id=script.id,
        stage=stage,
        from_status=previous.value,
        to_status=target.value,
        detail=detail,
        actor_id=actor_id,
    )
    return True


async def mark_script_for_submission(
    db: AsyncSession,
    *,
    submission_id: uuid.UUID,
    target: ScriptStatus,
    stage: str,
    detail: dict | None = None,
) -> BatchScript | None:
    script = await script_for_submission(db, submission_id)
    if script is None:
        return None
    await advance_script(db, script=script, target=target, stage=stage, detail=detail)
    batch = await get_batch(db, script.batch_id)
    if batch is not None:
        await refresh_batch_state(db, batch=batch)
    return script


async def raise_exception(
    db: AsyncSession,
    *,
    batch_id: uuid.UUID,
    script_id: uuid.UUID | None,
    stage: str,
    code: str,
    message: str,
    severity: str = "error",
    details: dict | None = None,
) -> ExceptionRecord:
    existing = (
        await db.execute(
            select(ExceptionRecord).where(
                ExceptionRecord.batch_id == batch_id,
                ExceptionRecord.script_id == script_id,
                ExceptionRecord.stage == stage,
                ExceptionRecord.code == code,
                ExceptionRecord.status == ExceptionStatus.OPEN,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    record = ExceptionRecord(
        batch_id=batch_id,
        script_id=script_id,
        stage=stage,
        code=code,
        message=message[:4000],
        details=dict(details or {}),
        severity=severity,
        status=ExceptionStatus.OPEN,
    )
    db.add(record)
    await db.flush()
    return record


async def mark_script_exception(
    db: AsyncSession,
    *,
    submission_id: uuid.UUID,
    stage: str,
    code: str,
    message: str,
    details: dict | None = None,
) -> None:
    script = await script_for_submission(db, submission_id)
    if script is None:
        return
    await raise_exception(
        db,
        batch_id=script.batch_id,
        script_id=script.id,
        stage=stage,
        code=code,
        message=message,
        details=details,
    )
    if script.status != ScriptStatus.EXCEPTION:
        previous = script.status
        script.status = ScriptStatus.EXCEPTION
        script.error_message = message[:2000]
        await db.flush()
        await record_event(
            db,
            batch_id=script.batch_id,
            script_id=script.id,
            stage=stage,
            from_status=previous.value,
            to_status=ScriptStatus.EXCEPTION.value,
            detail={"code": code, "message": message[:500]},
        )
    batch = await get_batch(db, script.batch_id)
    if batch is not None:
        await refresh_batch_state(db, batch=batch)


async def resolve_exception(
    db: AsyncSession,
    *,
    record: ExceptionRecord,
    actor: User,
    note: str,
) -> ExceptionRecord:
    record.status = ExceptionStatus.RESOLVED
    record.resolved_by_id = actor.id
    record.resolved_at = _now()
    record.resolution_note = note
    await db.flush()
    await audit_service.record(
        db,
        action="batch.exception.resolved",
        entity_type="exception",
        actor=actor,
        entity_id=record.id,
        description="Resolved an intake/processing exception.",
        new_value={"note": note},
    )
    return record


async def retry_script(
    db: AsyncSession, *, script: BatchScript, actor: User
) -> BatchScript:
    batch = await get_batch(db, script.batch_id)
    if batch is None:
        raise BatchError("Batch not found.")
    if batch.status == BatchStatus.PUBLISHED:
        raise BatchError("Published results cannot be reprocessed without reopening.")
    if script.status != ScriptStatus.EXCEPTION:
        raise BatchError("Only a script in the exception queue can be retried.")
    submission = await db.get(Submission, script.submission_id)
    if submission is None:
        raise BatchError("Submission not found.")

    script.status = ScriptStatus.SUBMITTED
    script.error_message = None
    await db.flush()
    open_exceptions = list(
        (
            await db.execute(
                select(ExceptionRecord).where(
                    ExceptionRecord.batch_id == batch.id,
                    ExceptionRecord.script_id == script.id,
                    ExceptionRecord.status == ExceptionStatus.OPEN,
                )
            )
        )
        .scalars()
        .all()
    )
    for record in open_exceptions:
        await resolve_exception(
            db,
            record=record,
            actor=actor,
            note="Retried after correcting the processing configuration.",
        )
    await record_event(
        db,
        batch_id=batch.id,
        script_id=script.id,
        stage="retry",
        from_status=ScriptStatus.EXCEPTION.value,
        to_status=ScriptStatus.SUBMITTED.value,
        actor_id=actor.id,
    )
    job = await job_service.enqueue(
        db,
        job_type=JobType.PROCESS_SUBMISSION,
        submission_id=submission.id,
        payload={
            "content_type": submission.original_content_type,
            "batch_id": str(batch.id),
            "batch_script_id": str(script.id),
            "retry": True,
        },
    )
    job.batch_id = batch.id
    job.batch_script_id = script.id
    db.add(
        BatchJob(
            batch_id=batch.id,
            script_id=script.id,
            stage="process",
            idempotency_key=f"batch:{batch.id}:script:{script.id}:process:{uuid.uuid4().hex[:8]}",
            processing_job_id=job.id,
            status="pending",
        )
    )
    await advance_script(
        db, script=script, target=ScriptStatus.INGESTING, stage="retry", detail={}
    )
    await refresh_batch_state(db, batch=batch)
    await audit_service.record(
        db,
        action="batch.script.retried",
        entity_type="batch_script",
        actor=actor,
        entity_id=script.id,
        description="Requeued a failed script.",
    )
    await job_service.notify_pending()
    return script


async def refresh_batch_state(db: AsyncSession, *, batch: ExamBatch) -> BatchStatus:
    scripts = list(
        (
            await db.execute(
                select(BatchScript).where(BatchScript.batch_id == batch.id)
            )
        )
        .scalars()
        .all()
    )
    if not scripts:
        return batch.status

    statuses = {s.status for s in scripts}
    target: BatchStatus | None = None
    if statuses <= _REVIEWED:
        target = BatchStatus.REVIEW_COMPLETE
    elif statuses <= _TERMINAL:
        target = BatchStatus.READY_FOR_REVIEW
    elif statuses & {ScriptStatus.TEACHER_REVIEW, ScriptStatus.REVIEW_COMPLETE}:
        target = BatchStatus.TEACHER_REVIEW
    elif statuses <= {ScriptStatus.EVALUATION_COMPLETE} | _TERMINAL:
        target = BatchStatus.EVALUATION_COMPLETE
    elif ScriptStatus.EVALUATION_RUNNING in statuses:
        target = BatchStatus.EVALUATION_RUNNING
    elif statuses <= {ScriptStatus.SEGMENTING, ScriptStatus.EVALUATION_RUNNING} | _TERMINAL:
        target = BatchStatus.SEGMENTING
    elif statuses <= {ScriptStatus.OCR_COMPLETE, ScriptStatus.SEGMENTING} | _TERMINAL:
        target = BatchStatus.OCR_COMPLETE
    elif ScriptStatus.OCR_RUNNING in statuses:
        target = BatchStatus.OCR_RUNNING
    elif statuses <= {ScriptStatus.INGESTING, ScriptStatus.OCR_RUNNING} | _TERMINAL:
        target = BatchStatus.INGESTING
    elif statuses <= {ScriptStatus.SUBMITTED, ScriptStatus.INGESTING} | _TERMINAL:
        target = BatchStatus.SUBMITTED

    if target is None or target == batch.status:
        return batch.status
    if not can_transition_batch(batch.status, target):
        # A derived state can skip an intermediate label (e.g. a single-script
        # batch whose OCR finishes before the API polls). Walk forward to the
        # target so the event trail still reflects a legal sequence.
        order = list(BatchStatus)
        try:
            start = order.index(batch.status)
            end = order.index(target)
        except ValueError:
            return batch.status
        if end > start:
            previous = batch.status
            batch.status = target
            await db.flush()
            await record_event(
                db,
                batch_id=batch.id,
                script_id=None,
                stage="batch_state",
                from_status=previous.value,
                to_status=target.value,
                detail={"derived": True},
            )
    else:
        previous = batch.status
        batch.status = target
        await db.flush()
        await record_event(
            db,
            batch_id=batch.id,
            script_id=None,
            stage="batch_state",
            from_status=previous.value,
            to_status=target.value,
            detail={"derived": True},
        )
    if target in {BatchStatus.READY_FOR_REVIEW, BatchStatus.REVIEW_COMPLETE}:
        batch.completed_at = _now()
    await db.flush()
    return batch.status


async def progress(db: AsyncSession, batch: ExamBatch) -> dict:
    rows = (
        await db.execute(
            select(BatchScript.status, func.count())
            .where(BatchScript.batch_id == batch.id)
            .group_by(BatchScript.status)
        )
    ).all()
    by_status = {status.value: int(count) for status, count in rows}
    open_exceptions = int(
        (
            await db.execute(
                select(func.count())
                .select_from(ExceptionRecord)
                .where(
                    ExceptionRecord.batch_id == batch.id,
                    ExceptionRecord.status == ExceptionStatus.OPEN,
                )
            )
        ).scalar_one()
    )
    total_scripts = sum(by_status.values())
    ready_scripts = sum(
        count
        for status, count in rows
        if status
        in {
            ScriptStatus.READY_FOR_REVIEW,
            ScriptStatus.TEACHER_REVIEW,
            ScriptStatus.REVIEW_COMPLETE,
            ScriptStatus.RESULTS_READY,
            ScriptStatus.PUBLISHED,
        }
    )
    needs_attention = open_exceptions > 0 or (
        batch.status == BatchStatus.READY_FOR_REVIEW
        and ready_scripts < total_scripts
    )
    return {
        "batch_id": batch.id,
        "status": batch.status,
        "display_status": "needs_attention" if needs_attention else batch.status.value,
        "needs_attention": needs_attention,
        "total_scripts": total_scripts,
        "ready_scripts": ready_scripts,
        "by_status": by_status,
        "open_exceptions": open_exceptions,
        "updated_at": batch.updated_at,
    }


async def update_job_ledger(
    db: AsyncSession, *, processing_job_id: uuid.UUID, status: str, error: str | None = None
) -> None:
    row = (
        await db.execute(
            select(BatchJob).where(BatchJob.processing_job_id == processing_job_id)
        )
    ).scalar_one_or_none()
    if row is not None:
        row.status = status
        row.error_message = error[:2000] if error else None
        await db.flush()
