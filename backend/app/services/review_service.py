"""Teacher review: accept, override and flag.

The AI score is never overwritten. A teacher decision is recorded both on the
answer (teacher_score / final_score) and as an immutable ``TeacherReview`` row,
plus an audit entry capturing the old and new values and the teacher's reason.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import (
    AnswerStatus,
    ReviewDecision,
    ScriptStatus,
    SubmissionStatus,
)
from app.models.answer import Answer
from app.models.batch import BatchScript
from app.models.evaluation import TeacherReview
from app.models.exam import Exam, Question
from app.models.submission import Submission
from app.models.user import User
from app.schemas.answer import ReviewRequest
from app.services import audit_service, batch_service, evaluation_service


class ReviewError(Exception):
    """Raised when a review action is invalid."""


async def _question(db: AsyncSession, question_id) -> Question:
    return (
        await db.execute(select(Question).where(Question.id == question_id))
    ).scalar_one()


async def review_answer(
    db: AsyncSession,
    *,
    answer: Answer,
    actor: User,
    data: ReviewRequest,
) -> Answer:
    question = await _question(db, answer.question_id)
    max_marks = float(question.max_marks)
    evaluation = await evaluation_service.latest_evaluation(db, answer.id)

    old_state = {
        "ai_score": float(answer.ai_score) if answer.ai_score is not None else None,
        "teacher_score": float(answer.teacher_score) if answer.teacher_score is not None else None,
        "final_score": float(answer.final_score) if answer.final_score is not None else None,
        "is_flagged": answer.is_flagged,
        "status": answer.status.value,
    }

    script = (
        await db.execute(
            select(BatchScript).where(BatchScript.submission_id == answer.submission_id)
        )
    ).scalar_one_or_none()
    submission = await db.get(Submission, answer.submission_id)
    if submission is not None and submission.review_state == "published":
        raise ReviewError(
            "This result is published. The examination cell must reopen it before "
            "any mark can change."
        )
    if script is not None and script.status in (
        ScriptStatus.REVIEW_COMPLETE,
        ScriptStatus.RESULTS_READY,
        ScriptStatus.PUBLISHED,
    ):
        raise ReviewError(
            "This review has already been submitted. Reopen publication to correct it."
        )
    if script is not None and data.action in (
        ReviewDecision.OVERRIDDEN,
        ReviewDecision.FLAGGED,
    ) and not (data.reason or "").strip():
        raise ReviewError("A reason is required for an override or flag.")

    teacher_score: Decimal | None = None
    if data.action == ReviewDecision.OVERRIDDEN:
        if data.teacher_score is None:
            raise ReviewError("A mark is required when overriding.")
        if data.teacher_score < 0 or data.teacher_score > max_marks:
            raise ReviewError(
                f"The mark must be between 0 and {max_marks:g} for {question.label}."
            )
        teacher_score = Decimal(str(round(float(data.teacher_score), 2)))
    elif data.action == ReviewDecision.ACCEPTED:
        if answer.ai_score is None:
            raise ReviewError(
                "There is no AI suggestion to accept for this answer; enter a mark instead."
            )
        teacher_score = Decimal(str(answer.ai_score))

    # Apply the decision.
    if data.action in (ReviewDecision.ACCEPTED, ReviewDecision.OVERRIDDEN):
        answer.teacher_score = teacher_score
        answer.final_score = teacher_score
        answer.is_reviewed = True
        answer.status = AnswerStatus.REVIEWED
        if data.action == ReviewDecision.ACCEPTED:
            answer.is_flagged = False
            answer.flag_reason = None
    elif data.action == ReviewDecision.FLAGGED:
        answer.is_flagged = True
        answer.flag_reason = data.reason or data.comment or "Flagged by examiner for review."
        if answer.is_reviewed:
            answer.status = AnswerStatus.REVIEWED
        else:
            answer.status = AnswerStatus.FLAGGED
    elif data.action == ReviewDecision.UNFLAGGED:
        answer.is_flagged = False
        answer.flag_reason = None
        if answer.is_reviewed:
            answer.status = AnswerStatus.REVIEWED
        elif answer.ai_score is not None:
            answer.status = AnswerStatus.EVALUATED

    if data.comment is not None:
        answer.teacher_comment = data.comment

    audit_reason = (data.reason or "").strip() or None
    if audit_reason is None:
        if data.action == ReviewDecision.ACCEPTED:
            audit_reason = "Accepted the AI suggestion."
        elif data.action == ReviewDecision.UNFLAGGED:
            audit_reason = "Cleared the review flag."
    review = TeacherReview(
        answer_id=answer.id,
        evaluation_id=evaluation.id if evaluation else None,
        reviewer_id=actor.id,
        decision=data.action,
        ai_score=answer.ai_score,
        teacher_score=teacher_score if teacher_score is not None else answer.teacher_score,
        comment=data.comment,
        reason=audit_reason,
    )
    db.add(review)
    await db.flush()

    await audit_service.record(
        db,
        action=f"answer.review.{data.action.value}",
        entity_type="answer",
        actor=actor,
        entity_id=answer.id,
        description=_describe(data, answer, old_state),
        old_value=old_state,
        new_value={
            "teacher_score": float(answer.teacher_score) if answer.teacher_score is not None else None,
            "final_score": float(answer.final_score) if answer.final_score is not None else None,
            "is_flagged": answer.is_flagged,
            "status": answer.status.value,
        },
        reason=audit_reason,
    )
    # Batch review progress: a decision moves the script into teacher review;
    # an explicit submit (separate route) is the only way to complete it.
    if script is not None:
        if script.status.value == "ready_for_review":
            await batch_service.advance_script(
                db,
                script=script,
                target=ScriptStatus.TEACHER_REVIEW,
                stage="teacher_review",
                detail={"answer_id": str(answer.id)},
                actor_id=actor.id,
            )
            batch = await batch_service.get_batch(db, script.batch_id)
            if batch is not None:
                await batch_service.refresh_batch_state(db, batch=batch)
        submission = await db.get(Submission, answer.submission_id)
        if submission is not None:
            submission.review_state = "in_progress"
    return answer


def _describe(data: ReviewRequest, answer: Answer, old_state: dict) -> str:
    ai = old_state.get("ai_score")
    if data.action == ReviewDecision.ACCEPTED:
        return f"Accepted the AI suggestion of {ai:g}." if ai is not None else "Accepted."
    if data.action == ReviewDecision.OVERRIDDEN:
        return f"Overrode AI score {ai!r} with {data.teacher_score:g}."
    if data.action == ReviewDecision.FLAGGED:
        return "Flagged the answer for manual review."
    return "Cleared the review flag."


async def recent_reviews(db: AsyncSession, answer_id) -> list[TeacherReview]:
    return list(
        (
            await db.execute(
                select(TeacherReview)
                .where(TeacherReview.answer_id == answer_id)
                .order_by(TeacherReview.created_at.desc())
            )
        )
        .scalars()
        .all()
    )


async def review_queue(db: AsyncSession, *, user: User) -> list[dict]:
    """Scripts ready for this reviewer, scoped by assignment.

    Provisioned teachers only see scripts on exams assigned to them, and only
    scripts assigned to them (or unassigned scripts on that exam). Chiefs see
    the same queue for moderation.
    """
    from app.services import rbac_service

    roles, provisioned = await rbac_service.active_roles(db, user)
    rows: list[dict] = []

    if not provisioned:
        from app.core.config import settings

        if settings.is_production:
            return []
        submissions = list(
            (
                await db.execute(
                    select(Submission)
                    .join(Exam, Submission.exam_id == Exam.id)
                    .where(
                        Exam.owner_id == user.id,
                        Submission.status == SubmissionStatus.READY_FOR_REVIEW,
                    )
                )
            )
            .scalars()
            .all()
        )
        for submission in submissions:
            rows.append(await _queue_item(db, submission=submission, script=None))
        return rows

    from app.db.enums import AssignmentRole
    from app.models.batch import ExamBatch
    from app.models.governance import ExamAssignment

    base = (
        select(BatchScript, Submission, Exam)
        .join(Submission, Submission.id == BatchScript.submission_id)
        .join(ExamBatch, ExamBatch.id == BatchScript.batch_id)
        .join(Exam, Exam.id == ExamBatch.exam_id)
        .where(
            # TEACHER_REVIEW is an in-progress review, not a processing or
            # exception state; include it so the teacher can resume. Scripts in
            # EXCEPTION/OCR/EVALUATION are never in the review queue.
            BatchScript.status.in_(
                [ScriptStatus.READY_FOR_REVIEW, ScriptStatus.TEACHER_REVIEW]
            )
        )
    )
    if rbac_service.UserRole.ADMIN in roles:
        stmt = base.where(Exam.institution_id == user.institution_id).order_by(
            Exam.created_at.desc(), BatchScript.sort_order
        )
    else:
        stmt = (
            base.join(
                ExamAssignment,
                (ExamAssignment.exam_id == Exam.id)
                & (ExamAssignment.user_id == user.id),
            )
            .where(
                ExamAssignment.role.in_(
                    [AssignmentRole.TEACHER, AssignmentRole.CHIEF_EXAMINER]
                )
            )
            .order_by(Exam.created_at.desc(), BatchScript.sort_order)
        )
    for script, submission, exam in (await db.execute(stmt)).all():
        if (
            script.assigned_teacher_id not in (None, user.id)
            and rbac_service.UserRole.CHIEF_EXAMINER not in roles
        ):
            continue
        rows.append(
            await _queue_item(db, submission=submission, script=script, exam=exam)
        )
    return rows


async def _queue_item(db: AsyncSession, *, submission, script, exam=None) -> dict:
    if exam is None:
        exam = await db.get(Exam, submission.exam_id)
    answers = list(
        (
            await db.execute(select(Answer).where(Answer.submission_id == submission.id))
        )
        .scalars()
        .all()
    )
    return {
        "script_id": script.id if script else None,
        "submission_id": submission.id,
        "exam_id": submission.exam_id,
        "exam_title": exam.title if exam else "",
        "student_name": submission.student_name,
        "student_roll": submission.student_roll,
        "status": script.status if script else submission.status,
        "page_count": submission.page_count,
        "answer_count": len(answers),
        "reviewed_count": sum(1 for a in answers if a.is_reviewed),
        "flagged_count": sum(1 for a in answers if a.is_flagged),
    }


async def submit_review(
    db: AsyncSession, *, submission, actor: User, note: str | None = None
) -> dict:
    from app.db.enums import TeacherSubmissionStatus
    from app.models.review import TeacherSubmission

    if submission.review_state == "published":
        raise ReviewError(
            "This result is published. The examination cell must reopen it before "
            "the review can be submitted again."
        )
    script = (
        await db.execute(
            select(BatchScript).where(BatchScript.submission_id == submission.id)
        )
    ).scalar_one_or_none()
    if script is not None and script.status in (
        ScriptStatus.RESULTS_READY,
        ScriptStatus.PUBLISHED,
    ):
        raise ReviewError("This script is published; reopen publication first.")
    answers = list(
        (
            await db.execute(select(Answer).where(Answer.submission_id == submission.id))
        )
        .scalars()
        .all()
    )
    if not answers:
        raise ReviewError("This submission has no answers to review.")
    unreviewed = [a for a in answers if not a.is_reviewed]
    if unreviewed:
        raise ReviewError(
            f"{len(unreviewed)} answer(s) still need a teacher decision before submitting."
        )
    missing_score = [a for a in answers if a.teacher_score is None]
    if missing_score:
        raise ReviewError("Every reviewed answer must have a teacher score.")

    total = sum((Decimal(str(a.teacher_score)) for a in answers), Decimal("0"))

    if script is not None:
        entry = (
            await db.execute(
                select(TeacherSubmission).where(
                    TeacherSubmission.script_id == script.id,
                    TeacherSubmission.teacher_id == actor.id,
                )
            )
        ).scalar_one_or_none()
        if entry is None:
            entry = TeacherSubmission(
                script_id=script.id,
                submission_id=submission.id,
                teacher_id=actor.id,
            )
            db.add(entry)
        entry.status = TeacherSubmissionStatus.SUBMITTED
        entry.submitted_at = dt.datetime.now(dt.UTC)
        entry.total_score = total
        entry.note = note
        await db.flush()

        if script.status == ScriptStatus.READY_FOR_REVIEW:
            await batch_service.advance_script(
                db, script=script, target=ScriptStatus.TEACHER_REVIEW, stage="review_submit"
            )
        if script.status == ScriptStatus.TEACHER_REVIEW:
            await batch_service.advance_script(
                db, script=script, target=ScriptStatus.REVIEW_COMPLETE, stage="review_submit"
            )
        batch = await batch_service.get_batch(db, script.batch_id)
        if batch is not None:
            await batch_service.refresh_batch_state(db, batch=batch)

    old_review_state = submission.review_state
    submission.review_state = "submitted"
    for answer in answers:
        if answer.status == AnswerStatus.EVALUATED:
            answer.status = AnswerStatus.REVIEWED
    if submission.status in (SubmissionStatus.READY_FOR_REVIEW, SubmissionStatus.REVIEWED):
        submission.status = SubmissionStatus.REVIEWED
    await db.flush()

    await audit_service.record(
        db,
        action="submission.review.submitted",
        entity_type="submission",
        actor=actor,
        entity_id=submission.id,
        description=f"Submitted review with total {float(total):g}.",
        old_value={"review_state": old_review_state},
        new_value={"review_state": "submitted", "teacher_total": float(total)},
    )
    return {
        "submission_id": submission.id,
        "script_id": script.id if script else None,
        "status": "submitted",
        "teacher_total": float(total),
        "answer_count": len(answers),
    }
