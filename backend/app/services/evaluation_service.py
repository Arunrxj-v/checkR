"""The evaluation engine.

Ties together: the answer + question + marking scheme, the provider abstraction,
the versioned prompts, output validation, and persistence.

Images are only loaded and passed when the configured evaluation model accepts
them (the Qwen2.5 evaluator is text-only and grades from the OCR
transcription) — loading megabytes of page images that would never be sent is
wasted memory on an 8 GB machine. Every evaluation records its provenance
(provider, OCR model, evaluation model, prompt/engine version, timings) so it
can be reproduced or deliberately re-run.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.ai.base import AIProviderError
from app.ai.factory import get_provider, get_stage_provider
from app.ai.types import EvaluationContext
from app.ai.validation import level_for, validate_evaluation
from app.core.config import settings
from app.core.logging import get_logger
from app.db.enums import AnswerStatus, EvaluationStatus
from app.models.answer import Answer, AnswerRegion
from app.models.evaluation import Evaluation, EvaluationCriterion
from app.models.exam import Exam, Question
from app.models.submission import Submission, SubmissionPage
from app.models.user import User
from app.prompts.registry import (
    CURRENT_ENGINE_VERSION,
    build_evaluation_prompt,
)
from app.services import audit_service, batch_service, cost_service
from app.storage import get_storage

logger = get_logger(__name__)


class EvaluationError(Exception):
    """Raised when an answer cannot be evaluated."""


def build_context(
    answer: Answer,
    question: Question,
    *,
    page_numbers: list[int],
    images: list[bytes],
) -> EvaluationContext:
    return EvaluationContext(
        question_label=question.label,
        question_text=question.text,
        question_type=question.question_type.value,
        max_marks=float(question.max_marks),
        expected_answer=question.expected_answer,
        guidance=question.guidance,
        keywords=list(question.keywords or []),
        criteria=[
            {
                "name": c.name,
                "description": c.description,
                "max_marks": float(c.max_marks),
            }
            for c in question.criteria
        ],
        transcription=answer.transcription or "",
        ocr_confidence=answer.ocr_confidence,
        images=images,
        submission_ref=answer.submission_id.hex[:8],
    )


async def load_answer_images(
    db: AsyncSession, answer_id: uuid.UUID, *, max_images: int = 6
) -> tuple[list[bytes], list[int]]:
    """Read the processed page images covering an answer's regions.

    Returns ``(images, page_numbers)``. Media is streamed from storage and kept
    bounded so a long continuation answer cannot exhaust memory.
    """
    region_rows = (
        (
            await db.execute(
                select(AnswerRegion)
                .where(AnswerRegion.answer_id == answer_id)
                .order_by(AnswerRegion.y0)
            )
        )
        .scalars()
        .all()
    )
    page_ids: list[uuid.UUID] = []
    for region in region_rows:
        if region.page_id not in page_ids:
            page_ids.append(region.page_id)

    if not page_ids:
        return [], []

    pages = (
        (
            await db.execute(
                select(SubmissionPage)
                .where(SubmissionPage.id.in_(page_ids))
                .order_by(SubmissionPage.page_number)
            )
        )
        .scalars()
        .all()
    )

    storage = get_storage()
    images: list[bytes] = []
    numbers: list[int] = []
    for page in pages[:max_images]:
        key = page.processed_storage_key or page.original_storage_key
        if not key:
            continue
        try:
            images.append(await storage.read(key))
            numbers.append(page.page_number)
        except Exception as exc:  # a missing derivative must not abort the run
            logger.warning("Could not read page %s image: %s", page.page_number, exc)
    return images, numbers


async def _supersede_previous(db: AsyncSession, answer_id: uuid.UUID) -> None:
    previous = (
        (
            await db.execute(
                select(Evaluation).where(
                    Evaluation.answer_id == answer_id,
                    Evaluation.status == EvaluationStatus.VALID,
                )
            )
        )
        .scalars()
        .all()
    )
    for evaluation in previous:
        evaluation.status = EvaluationStatus.SUPERSEDED


async def _ocr_provenance(
    db: AsyncSession, answer: Answer
) -> tuple[str | None, datetime | None]:
    """The OCR model that produced this answer's text, and when it finished.

    Resolves the answer's page mapping (detected regions first, then the
    recorded ``source_pages`` fallback) and takes the newest OCR result on
    those pages. Returns ``(None, None)`` when no OCR row exists (e.g. seeded
    evaluations).
    """
    from app.models.answer import OCRResult
    from app.services.page_mapping import build_answer_page_mapping

    pages = (
        (
            await db.execute(
                select(SubmissionPage)
                .where(SubmissionPage.submission_id == answer.submission_id)
                .order_by(SubmissionPage.page_number)
            )
        )
        .scalars()
        .all()
    )
    regions = (
        (
            await db.execute(
                select(AnswerRegion).where(AnswerRegion.answer_id == answer.id)
            )
        )
        .scalars()
        .all()
    )
    mapping = build_answer_page_mapping(
        regions=regions, pages=pages, detection_meta=answer.detection_meta
    )
    page_ids = [page.page_id for page in mapping.pages]
    if not page_ids:
        return None, None

    row = (
        await db.execute(
            select(OCRResult.model, OCRResult.created_at)
            .where(OCRResult.page_id.in_(page_ids))
            .order_by(OCRResult.created_at.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None, None
    return str(row[0]), row[1]


async def evaluate_answer(
    db: AsyncSession,
    *,
    answer: Answer,
    question: Question,
    force: bool = False,
    actor=None,
    provider=None,
) -> Evaluation | None:
    """Evaluate a single answer and persist the result.

    Returns ``None`` (after marking the answer failed) if the provider could not
    produce a usable result — the caller/worker decides whether to retry.

    ``provider`` overrides the configured provider (used by the deterministic
    development seed only). Production paths always use the configured runtime.
    """
    if answer.status == AnswerStatus.EVALUATED and not force:
        return None
    if answer.status == AnswerStatus.REVIEWED or answer.is_reviewed:
        # A human already decided; never silently overwrite their work, even
        # when a caller asks for a forced re-evaluation.
        return None

    if provider is None and not settings.evaluation_enabled:
        raise EvaluationError("AI evaluation is disabled (EVALUATION_ENABLED=false).")

    if actor is None:
        # Worker-initiated evaluations act on behalf of the teacher who owns the
        # submission, so the audit trail stays attributable to a person.
        owner_id = (
            await db.execute(
                select(Submission.created_by_id).where(Submission.id == answer.submission_id)
            )
        ).scalar_one_or_none()
        if owner_id is not None:
            actor = (
                await db.execute(select(User).where(User.id == owner_id))
            ).scalar_one_or_none()

    # Ensure the marking scheme is loaded.
    if "criteria" not in question.__dict__ or question.criteria is None:
        question = (
            await db.execute(
                select(Question)
                .where(Question.id == question.id)
                .options(selectinload(Question.criteria))
            )
        ).scalar_one()

    images: list[bytes] = []
    page_numbers: list[int] = []
    context = build_context(answer, question, page_numbers=page_numbers, images=images)
    _, _, prompt_version = build_evaluation_prompt(context)

    explicit_provider = provider is not None
    provider = provider or get_provider()
    if provider is not None and not explicit_provider and (
        settings.ai_evaluation_provider or settings.ai_evaluation_model
    ):
        provider = get_stage_provider("evaluation")

    # Only load page images when the evaluation model can actually receive
    # them; the text-only evaluator grades from the OCR transcription.
    accepts_images = True
    checker = getattr(provider, "accepts_evaluation_images", None)
    if checker is not None:
        try:
            accepts_images = bool(await checker())
        except Exception:  # capability unknown -> do not waste memory loading
            logger.warning("Could not determine image capability; evaluating from text.")
            accepts_images = False
    if accepts_images:
        images, page_numbers = await load_answer_images(db, answer.id)
        context = build_context(
            answer, question, page_numbers=page_numbers, images=images
        )

    submission = await db.get(Submission, answer.submission_id)
    exam = await db.get(Exam, submission.exam_id) if submission is not None else None
    if not explicit_provider:
        cost_service.assert_provider_allowed(exam, provider.name)
        await cost_service.assert_budget(
            db,
            exam_id=exam.id if exam is not None else None,
            batch_id=submission.batch_id if submission is not None else None,
        )

    answer.status = AnswerStatus.EVALUATING
    await db.flush()

    import time

    started = time.perf_counter()
    try:
        result = await provider.evaluate_answer(context, prompt_version=prompt_version)
    except AIProviderError as exc:
        answer.status = AnswerStatus.FAILED
        answer.error_message = str(exc)
        await db.flush()
        logger.warning("Evaluation failed for answer %s: %s", answer.id, exc)
        if not exc.retryable:
            await audit_service.record(
                db,
                action="answer.evaluation_failed",
                entity_type="answer",
                entity_id=answer.id,
                description=f"AI provider error: {exc}",
            )
        return None
    except Exception as exc:  # unexpected provider bug
        answer.status = AnswerStatus.FAILED
        answer.error_message = f"Unexpected evaluation error: {exc}"
        await db.flush()
        logger.exception("Unexpected evaluation error for answer %s", answer.id)
        return None

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    script = await batch_service.script_for_submission(db, answer.submission_id) if submission else None
    batch = await batch_service.get_batch(db, script.batch_id) if script is not None else None
    if not explicit_provider:
        await cost_service.record_usage(
            db,
            stage="evaluation",
            provider=result.provider or provider.name,
            model=result.model or getattr(provider, "evaluation_model", None) or provider.model,
            prompt_version=result.prompt_version or prompt_version,
            exam_id=exam.id if exam is not None else None,
            batch_id=submission.batch_id if submission is not None else None,
            script_id=script.id if script is not None else None,
            answer_id=answer.id,
            input_text=(question.text or "") + "\n" + (answer.transcription or ""),
            output_text=result.reasoning,
            latency_ms=elapsed_ms,
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.output_tokens,
        )

    validation = validate_evaluation(
        result,
        max_marks=float(question.max_marks),
        criteria_scheme=context.criteria,
        transcript=answer.transcription or "",
    )
    sanitized = validation.result
    level = level_for(sanitized.confidence)

    ocr_model, ocr_completed_at = await _ocr_provenance(db, answer)

    await _supersede_previous(db, answer.id)

    evaluation = Evaluation(
        answer_id=answer.id,
        rubric_version_id=batch.rubric_version_id if batch is not None else None,
        provider=sanitized.provider,
        model=sanitized.model,
        model_version=getattr(provider, "model", None),
        prompt_version=sanitized.prompt_version or prompt_version,
        engine_version=CURRENT_ENGINE_VERSION,
        is_mock=sanitized.is_mock,
        status=EvaluationStatus.VALID if validation.is_valid else EvaluationStatus.INVALID,
        awarded_marks=Decimal(str(sanitized.awarded_marks)),
        max_marks=Decimal(str(sanitized.max_marks)),
        confidence=sanitized.confidence,
        confidence_level=level,
        reasoning=sanitized.reasoning,
        strengths=sanitized.strengths,
        gaps=sanitized.gaps,
        contradictions=sanitized.contradictions,
        flags=sanitized.flags,
        raw_response=sanitized.raw if isinstance(sanitized.raw, dict) else {},
        validation_notes=validation.notes,
        # Provenance: which models produced this result, and how long it took.
        ocr_model=ocr_model,
        ocr_completed_at=ocr_completed_at,
        processing_duration_ms=sanitized.duration_ms,
    )
    db.add(evaluation)
    await db.flush()

    for index, criterion in enumerate(sanitized.criteria):
        db.add(
            EvaluationCriterion(
                evaluation_id=evaluation.id,
                name=criterion.name,
                max_marks=Decimal(str(criterion.max_marks)),
                awarded_marks=Decimal(str(criterion.awarded_marks)),
                satisfied=criterion.satisfied,
                comment=criterion.comment,
                order_index=index,
                evidence=list(criterion.evidence),
                missing_elements=list(criterion.missing_elements),
                needs_human_review=criterion.needs_human_review,
            )
        )

    # Update the answer's provisional AI result (teacher fields untouched).
    answer.ai_score = Decimal(str(sanitized.awarded_marks))
    answer.max_marks = Decimal(str(question.max_marks))
    answer.ai_confidence = sanitized.confidence
    answer.ai_confidence_level = level
    answer.status = AnswerStatus.EVALUATED
    answer.error_message = None

    should_flag = (
        not validation.is_valid
        or sanitized.confidence < settings.ai_confidence_medium
        or bool(sanitized.contradictions)
        or bool(sanitized.flags)
        or answer.is_handwriting_uncertain
    )
    answer.is_flagged = should_flag
    if should_flag:
        reasons = list(sanitized.flags)
        if sanitized.confidence < settings.ai_confidence_medium:
            reasons.insert(0, f"Low AI confidence ({sanitized.confidence:.0%}).")
        if answer.is_handwriting_uncertain:
            reasons.insert(0, "Handwriting could not be read confidently.")
        reason_text = " ".join(r for r in reasons if r).strip()
        answer.flag_reason = reason_text[:1000] if reason_text else "Flagged for manual review."
        if answer.status == AnswerStatus.EVALUATED:
            answer.status = AnswerStatus.FLAGGED

    await db.flush()
    await audit_service.record(
        db,
        action="answer.evaluated",
        entity_type="answer",
        actor=actor,
        entity_id=answer.id,
        description=(
            f"AI evaluation ({sanitized.provider}): "
            f"{sanitized.awarded_marks:g}/{float(question.max_marks):g} "
            f"({sanitized.confidence:.0%} confidence)."
        ),
        new_value={
            "awarded_marks": sanitized.awarded_marks,
            "max_marks": float(question.max_marks),
            "confidence": sanitized.confidence,
            "provider": sanitized.provider,
            "model": sanitized.model,
            "ocr_model": ocr_model,
            "prompt_version": evaluation.prompt_version,
            "processing_duration_ms": sanitized.duration_ms,
            "is_mock": sanitized.is_mock,
        },
    )
    return evaluation


async def latest_evaluation(db: AsyncSession, answer_id: uuid.UUID) -> Evaluation | None:
    return (
        await db.execute(
            select(Evaluation)
            .where(Evaluation.answer_id == answer_id)
            .options(selectinload(Evaluation.criteria))
            .order_by(Evaluation.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def evaluation_history(db: AsyncSession, answer_id: uuid.UUID) -> list[Evaluation]:
    return list(
        (
            await db.execute(
                select(Evaluation)
                .where(Evaluation.answer_id == answer_id)
                .options(selectinload(Evaluation.criteria))
                .order_by(Evaluation.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
