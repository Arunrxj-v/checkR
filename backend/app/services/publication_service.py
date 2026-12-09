"""Explicit result publication and student visibility.

Publication is separate from review. It computes a new immutable version from
teacher scores only, writes per-student rows, and is audited. A student can read
only their own row while the publication is in the ``published`` state.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import (
    BatchStatus,
    PublicationStatus,
    RevaluationStatus,
    ScriptStatus,
    SubmissionStatus,
)
from app.models.answer import Answer
from app.models.batch import BatchScript, ExamBatch
from app.models.exam import Exam
from app.models.governance import (
    PublishedResult,
    ResultPublication,
    RevaluationRequest,
)
from app.models.submission import Submission
from app.models.user import User
from app.services import audit_service, batch_service

_OPEN_EXCEPTION = "open"


class PublicationError(Exception):
    pass


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def readiness(db: AsyncSession, exam: Exam) -> dict:
    submissions = list(
        (
            await db.execute(select(Submission).where(Submission.exam_id == exam.id))
        )
        .scalars()
        .all()
    )
    answer_rows = (
        await db.execute(
            select(func.count())
            .select_from(Answer)
            .join(Submission, Answer.submission_id == Submission.id)
            .where(Submission.exam_id == exam.id, Answer.is_reviewed.is_(False))
        )
    ).scalar_one()
    exceptions = (
        await db.execute(
            select(func.count())
            .select_from(BatchScript)
            .join(ExamBatch, BatchScript.batch_id == ExamBatch.id)
            .where(
                ExamBatch.exam_id == exam.id,
                BatchScript.status == ScriptStatus.EXCEPTION,
            )
        )
    ).scalar_one()
    batch_review_complete = (
        await db.execute(
            select(func.count())
            .select_from(BatchScript)
            .join(ExamBatch, BatchScript.batch_id == ExamBatch.id)
            .where(
                ExamBatch.exam_id == exam.id,
                BatchScript.status.in_(
                    [
                        ScriptStatus.REVIEW_COMPLETE,
                        ScriptStatus.RESULTS_READY,
                        ScriptStatus.PUBLISHED,
                    ]
                ),
            )
        )
    ).scalar_one()
    batch_submission_ids = set(
        (
            await db.execute(
                select(BatchScript.submission_id)
                .join(ExamBatch, BatchScript.batch_id == ExamBatch.id)
                .where(ExamBatch.exam_id == exam.id)
            )
        ).scalars().all()
    )
    # Legacy submissions predate batch scripts. They are publishable when the
    # review has been submitted/finalised and every answer has a decision.
    legacy_review_complete = 0
    for submission in submissions:
        if submission.id in batch_submission_ids:
            continue
        legacy_answers = list(
            (
                await db.execute(
                    select(Answer).where(Answer.submission_id == submission.id)
                )
            ).scalars().all()
        )
        if (
            legacy_answers
            and all(answer.is_reviewed for answer in legacy_answers)
            and (
                submission.review_state in {"submitted", "published"}
                or (
                    submission.review_state == "not_started"
                    and submission.status == SubmissionStatus.COMPLETED
                )
            )
        ):
            legacy_review_complete += 1
    review_complete = int(batch_review_complete) + legacy_review_complete

    reasons: list[str] = []
    if not submissions:
        reasons.append("No scripts have been uploaded.")
    if int(exceptions):
        reasons.append(f"{int(exceptions)} script(s) are still in the exception queue.")
    if int(answer_rows):
        reasons.append(f"{int(answer_rows)} answer(s) still need a teacher decision.")
    if submissions and review_complete < len(submissions):
        reasons.append(
            f"{len(submissions) - review_complete} script review(s) are not submitted."
        )

    return {
        "exam_id": exam.id,
        "total_scripts": len(submissions),
        "review_complete": review_complete,
        "unresolved_exceptions": int(exceptions),
        "unreviewed_answers": int(answer_rows),
        "ready": not reasons,
        "reasons": reasons,
    }


async def current_publication(
    db: AsyncSession, exam_id: uuid.UUID
) -> ResultPublication | None:
    return (
        await db.execute(
            select(ResultPublication)
            .where(ResultPublication.exam_id == exam_id)
            .order_by(ResultPublication.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def publish(
    db: AsyncSession,
    *,
    exam: Exam,
    actor: User,
    comment: str | None = None,
) -> ResultPublication:
    state = await readiness(db, exam)
    if not state["ready"]:
        raise PublicationError(" ".join(state["reasons"]))

    submissions = list(
        (
            await db.execute(select(Submission).where(Submission.exam_id == exam.id))
        )
        .scalars()
        .all()
    )
    rows: list[dict] = []
    for submission in submissions:
        answers = list(
            (
                await db.execute(
                    select(Answer).where(Answer.submission_id == submission.id)
                )
            )
            .scalars()
            .all()
        )
        missing = [a for a in answers if a.teacher_score is None]
        if missing:
            raise PublicationError(
                f"{submission.student_roll or submission.id}: "
                "every answer must have a teacher score."
            )
        total = sum((Decimal(str(a.teacher_score)) for a in answers), Decimal("0"))
        maximum = sum((Decimal(str(a.max_marks)) for a in answers), Decimal("0"))
        percentage = float(total / maximum * 100) if maximum else None
        rows.append(
            {
                "submission": submission,
                "total": total,
                "maximum": maximum,
                "percentage": percentage,
            }
        )

    previous = await current_publication(db, exam.id)
    # Only one publication may be live. Older published versions remain for
    # audit but are superseded, so a republish cannot leave duplicate student
    # results visible.
    prior_versions = (
        await db.execute(
            select(ResultPublication).where(
                ResultPublication.exam_id == exam.id,
                ResultPublication.status == PublicationStatus.PUBLISHED,
            )
        )
    ).scalars().all()
    for old in prior_versions:
        old.status = PublicationStatus.SUPERSEDED
    version = (previous.version + 1) if previous else 1
    snapshot = {
        "exam_id": str(exam.id),
        "title": exam.title,
        "subject": exam.subject,
        "version": version,
        "generated_at": _now().isoformat(),
        "results": [
            {
                "submission_id": str(row["submission"].id),
                "student_roll": row["submission"].student_roll,
                "student_name": row["submission"].student_name,
                "teacher_total": float(row["total"]),
                "max_marks": float(row["maximum"]),
                "percentage": row["percentage"],
            }
            for row in rows
        ],
        "comment": comment,
    }

    publication = ResultPublication(
        exam_id=exam.id,
        institution_id=exam.institution_id,
        status=PublicationStatus.PUBLISHED,
        version=version,
        snapshot=snapshot,
        published_by_id=actor.id,
        published_at=_now(),
    )
    db.add(publication)
    await db.flush()

    for row in rows:
        submission = row["submission"]
        student_user_id = submission.student_user_id
        if student_user_id is None and submission.student_roll:
            student_user_id = (
                await db.execute(
                    select(User.id)
                    .where(
                        User.student_roll == submission.student_roll,
                        User.institution_id == exam.institution_id,
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
        db.add(
            PublishedResult(
                publication_id=publication.id,
                submission_id=submission.id,
                student_user_id=student_user_id,
                student_roll=submission.student_roll,
                total_marks=row["total"],
                max_marks=row["maximum"],
                percentage=row["percentage"],
            )
        )
        submission.status = SubmissionStatus.COMPLETED
        submission.review_state = "published"

    batches = list(
        (
            await db.execute(select(ExamBatch).where(ExamBatch.exam_id == exam.id))
        )
        .scalars()
        .all()
    )
    for batch in batches:
        old_batch_status = batch.status
        batch.status = BatchStatus.PUBLISHED
        batch.completed_at = _now()
        await batch_service.record_event(
            db,
            batch_id=batch.id,
            script_id=None,
            stage="publication",
            from_status=old_batch_status.value,
            to_status=BatchStatus.PUBLISHED.value,
            detail={"publication_id": str(publication.id), "version": version},
            actor_id=actor.id,
        )
        scripts = list(
            (
                await db.execute(
                    select(BatchScript).where(BatchScript.batch_id == batch.id)
                )
            )
            .scalars()
            .all()
        )
        for script in scripts:
            old_script_status = script.status
            script.status = ScriptStatus.PUBLISHED
            await batch_service.record_event(
                db,
                batch_id=batch.id,
                script_id=script.id,
                stage="publication",
                from_status=old_script_status.value,
                to_status=ScriptStatus.PUBLISHED.value,
                detail={"publication_id": str(publication.id), "version": version},
                actor_id=actor.id,
            )

    exam.published_at = _now()
    await db.flush()

    await audit_service.record(
        db,
        action="results.published",
        entity_type="result_publication",
        actor=actor,
        entity_id=publication.id,
        description=f"Published results version {version} for '{exam.title}'.",
        old_value=(
            {
                "version": previous.version,
                "status": previous.status.value,
            }
            if previous
            else None
        ),
        new_value={
            "version": version,
            "scripts": len(rows),
            "comment": comment,
        },
        institution_id=exam.institution_id,
    )
    return publication


async def reopen(
    db: AsyncSession, *, exam: Exam, actor: User, reason: str
) -> ResultPublication:
    if not reason.strip():
        raise PublicationError("A reason is required to reopen published results.")
    publication = await current_publication(db, exam.id)
    if publication is None or publication.status != PublicationStatus.PUBLISHED:
        raise PublicationError("There are no published results to reopen.")

    publication.status = PublicationStatus.REOPENED
    publication.reopened_by_id = actor.id
    publication.reopened_at = _now()
    publication.reopen_reason = reason.strip()
    exam.published_at = None

    batches = list(
        (
            await db.execute(select(ExamBatch).where(ExamBatch.exam_id == exam.id))
        )
        .scalars()
        .all()
    )
    for batch in batches:
        old_batch_status = batch.status
        batch.status = BatchStatus.TEACHER_REVIEW
        await batch_service.record_event(
            db,
            batch_id=batch.id,
            script_id=None,
            stage="publication_reopen",
            from_status=old_batch_status.value,
            to_status=BatchStatus.TEACHER_REVIEW.value,
            detail={"publication_id": str(publication.id)},
            actor_id=actor.id,
        )
        scripts = list(
            (
                await db.execute(
                    select(BatchScript).where(BatchScript.batch_id == batch.id)
                )
            )
            .scalars()
            .all()
        )
        for script in scripts:
            old_script_status = script.status
            script.status = ScriptStatus.TEACHER_REVIEW
            await batch_service.record_event(
                db,
                batch_id=batch.id,
                script_id=script.id,
                stage="publication_reopen",
                from_status=old_script_status.value,
                to_status=ScriptStatus.TEACHER_REVIEW.value,
                detail={"publication_id": str(publication.id)},
                actor_id=actor.id,
            )
        for submission in (
            await db.execute(
                select(Submission).where(Submission.exam_id == exam.id)
            )
        ).scalars().all():
            if submission.review_state == "published":
                submission.review_state = "in_progress"
            if submission.status == SubmissionStatus.COMPLETED:
                submission.status = SubmissionStatus.REVIEWED
    await db.flush()

    await audit_service.record(
        db,
        action="results.reopened",
        entity_type="result_publication",
        actor=actor,
        entity_id=publication.id,
        description="Reopened published results for correction.",
        old_value={"status": PublicationStatus.PUBLISHED.value},
        new_value={"status": PublicationStatus.REOPENED.value},
        reason=reason.strip(),
        institution_id=exam.institution_id,
    )
    return publication


async def published_results_for_student(
    db: AsyncSession, *, user: User, exam_id: uuid.UUID | None = None
) -> list[tuple[PublishedResult, ResultPublication, Exam]]:
    if not user.student_roll:
        return []
    stmt = (
        select(PublishedResult, ResultPublication, Exam)
        .join(
            ResultPublication,
            ResultPublication.id == PublishedResult.publication_id,
        )
        .join(Exam, Exam.id == ResultPublication.exam_id)
        .where(
            ResultPublication.status == PublicationStatus.PUBLISHED,
            PublishedResult.student_user_id == user.id,
        )
    )
    if exam_id is not None:
        stmt = stmt.where(ResultPublication.exam_id == exam_id)
    rows = (await db.execute(stmt)).all()
    if rows:
        return list(rows)
    # Roll-number fallback for students provisioned before account linking.
    stmt = (
        select(PublishedResult, ResultPublication, Exam)
        .join(ResultPublication, ResultPublication.id == PublishedResult.publication_id)
        .join(Exam, Exam.id == ResultPublication.exam_id)
        .where(
            ResultPublication.status == PublicationStatus.PUBLISHED,
            PublishedResult.student_roll == user.student_roll,
            PublishedResult.student_user_id.is_(None),
            Exam.institution_id == user.institution_id,
        )
    )
    if exam_id is not None:
        stmt = stmt.where(ResultPublication.exam_id == exam_id)
    return list((await db.execute(stmt)).all())


async def request_revaluation(
    db: AsyncSession,
    *,
    user: User,
    exam_id: uuid.UUID,
    reason: str,
    window_days: int,
) -> RevaluationRequest:
    rows = await published_results_for_student(db, user=user, exam_id=exam_id)
    if not rows:
        raise PublicationError("Published result not found.")
    result, publication, _exam = rows[0]
    if publication.published_at is None:
        raise PublicationError("Published result not found.")
    published_at = publication.published_at
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=dt.UTC)
    if _now() > published_at + dt.timedelta(days=window_days):
        raise PublicationError("The revaluation window is closed.")

    existing = (
        await db.execute(
            select(RevaluationRequest).where(
                RevaluationRequest.publication_id == publication.id,
                RevaluationRequest.student_user_id == user.id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    record = RevaluationRequest(
        publication_id=publication.id,
        exam_id=exam_id,
        student_user_id=user.id,
        student_roll=user.student_roll or result.student_roll or "",
        reason=reason.strip(),
        status=RevaluationStatus.REQUESTED,
    )
    db.add(record)
    await db.flush()
    await audit_service.record(
        db,
        action="result.revaluation.requested",
        entity_type="revaluation_request",
        actor=user,
        entity_id=record.id,
        description="Student requested revaluation.",
        new_value={"exam_id": str(exam_id)},
        institution_id=user.institution_id,
    )
    return record
