"""Async processing pipeline.

Stages, each resumable and independently retryable:

  1. ``process_submission`` — extract/validate pages, preprocess, transcribe.
  2. ``segment_answers``    — associate written content with questions.
  3. ``evaluate_submission``— AI-evaluate every detected answer.
  4. ``preprocess_page`` / ``ocr_page`` — repair a single failed page.
  5. ``generate_result``    — recompute totals.

Nothing here blocks an HTTP request: the API only enqueues jobs.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.ai.base import AIProvider, AIProviderError
from app.ai.factory import get_provider, get_stage_provider
from app.ai.validation import validate_ocr
from app.core.config import settings
from app.core.logging import get_logger
from app.db.enums import (
    AnswerStatus,
    JobType,
    PageStatus,
    ScriptStatus,
    SubmissionStatus,
)
from app.imaging import (
    DocumentError,
    is_pdf,
    normalise_upload_image,
    preprocess_page,
    render_pdf_pages,
)
from app.models.answer import Answer, AnswerRegion, OCRResult
from app.models.exam import Exam, Question
from app.models.job import ProcessingJob
from app.models.submission import Submission, SubmissionPage
from app.prompts.registry import CURRENT_OCR_PROMPT_VERSION
from app.segmentation import segment_answers
from app.services import (
    batch_service,
    cost_service,
    evaluation_service,
    job_service,
    result_service,
)
from app.services.page_mapping import resolve_region_page
from app.storage import KeySpace, build_key, get_storage

logger = get_logger(__name__)


class ProcessingError(Exception):
    """Raised when a stage cannot complete.

    ``retryable=False`` is used for configuration/policy failures that would
    fail identically on every attempt.
    """

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = True,
        kind: str = "",
        details: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.kind = kind
        self.details = dict(details or {})


async def preflight_ai(provider: AIProvider | None = None) -> None:
    """Fail fast — and explicitly — when local inference cannot run.

    Providers that can check themselves (Ollama) raise an :class:`AIProviderError`
    with an actionable message. Nothing here ever falls back to a mock.
    """
    provider = provider or get_provider()
    checker = getattr(provider, "require_available", None)
    if callable(checker):
        await checker()


def _fatal_ai_error(exc: AIProviderError) -> bool:
    """Errors that make every remaining page/answer fail the same way."""
    return exc.kind in (
        "unavailable",
        "model_missing",
        "config",
        "context_length",
    )


# --------------------------------------------------------------------------- #
# Page extraction & preprocessing
# --------------------------------------------------------------------------- #
async def _extract_pages(db: AsyncSession, submission: Submission, content_type: str) -> int:
    """Rasterise the original upload into page images and store them."""
    storage = get_storage()
    if not submission.original_storage_key:
        raise ProcessingError("Submission has no stored original file.")

    data = await storage.read(submission.original_storage_key)

    if is_pdf(content_type, submission.original_filename, data):
        rendered = render_pdf_pages(data, max_pages=settings.max_submission_pages)
        source_pages = [
            (p.page_number, p.image_bytes, p.width, p.height, "image/png") for p in rendered
        ]
    else:
        normalised = normalise_upload_image(data, content_type=content_type)
        source_pages = [(1, normalised, None, None, "image/png")]

    # Replace any previously extracted pages (idempotent re-run).
    existing = (
        await db.execute(
            select(SubmissionPage).where(SubmissionPage.submission_id == submission.id)
        )
    ).scalars().all()
    if existing:
        for page in existing:
            await db.delete(page)
        await db.flush()

    for page_number, image_bytes, width, height, mime in source_pages:
        key = build_key(
            KeySpace.PAGES, str(submission.id), f"page_{page_number:03d}_original.png"
        )
        await storage.save(key, image_bytes, content_type=mime)
        db.add(
            SubmissionPage(
                submission_id=submission.id,
                page_number=page_number,
                original_storage_key=key,
                width=width,
                height=height,
                status=PageStatus.UPLOADED,
            )
        )

    submission.page_count = len(source_pages)
    submission.processed_page_count = 0
    await db.flush()
    return len(source_pages)


async def _preprocess_and_store(page: SubmissionPage) -> None:
    storage = get_storage()
    raw = await storage.read(page.original_storage_key)
    result = preprocess_page(raw)

    processed_key = build_key(
        KeySpace.PROCESSED, str(page.submission_id), f"page_{page.page_number:03d}.jpg"
    )
    thumb_key = build_key(
        KeySpace.THUMBNAILS, str(page.submission_id), f"page_{page.page_number:03d}.jpg"
    )
    await storage.save(processed_key, result.processed, content_type="image/jpeg")
    await storage.save(thumb_key, result.thumbnail, content_type="image/jpeg")

    page.processed_storage_key = processed_key
    page.thumbnail_storage_key = thumb_key
    page.width = result.width
    page.height = result.height
    page.deskew_angle = result.deskew_angle
    page.preprocessing_meta = {
        "applied": result.applied,
        "rotation_degrees": result.rotation_degrees,
        "deskew_angle": result.deskew_angle,
    }
    page.status = PageStatus.PREPROCESSED


async def _latest_ocr_text(db: AsyncSession, page: SubmissionPage) -> str | None:
    """The stored transcription for a page, if any (used as continuation context)."""
    row = (
        await db.execute(
            select(OCRResult)
            .where(OCRResult.page_id == page.id)
            .order_by(OCRResult.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return row.text if row else None


async def _previous_page_context(
    db: AsyncSession, pages: list[SubmissionPage], page: SubmissionPage
) -> str | None:
    """Tail of the previous page's transcription, so continuations are visible."""
    index = next((i for i, p in enumerate(pages) if p.id == page.id), None)
    if index is None or index == 0:
        return None
    previous = pages[index - 1]
    if previous.page_number != page.page_number - 1:
        return None
    text = await _latest_ocr_text(db, previous)
    return text[-1200:] if text else None


async def _transcribe_page(
    db: AsyncSession,
    page: SubmissionPage,
    *,
    force: bool = False,
    previous_context: str | None = None,
) -> str | None:
    """OCR a page, reusing an existing result unless ``force`` is set.

    A stored result is only reused when it came from the *same* prompt
    version **and** the same OCR model — switching models must not silently
    serve stale transcriptions. Returns the page's transcription.
    """
    provider = get_provider()
    if settings.ai_ocr_provider or settings.ai_ocr_model:
        provider = get_stage_provider("ocr")
    ocr_model = getattr(provider, "ocr_model", None) or provider.model

    if not force:
        existing = (
            await db.execute(
                select(OCRResult)
                .where(
                    OCRResult.page_id == page.id,
                    OCRResult.prompt_version == CURRENT_OCR_PROMPT_VERSION,
                    OCRResult.model == ocr_model,
                )
                .order_by(OCRResult.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is not None:
            page.ocr_confidence = existing.confidence
            page.status = PageStatus.OCR_DONE
            return existing.text

    storage = get_storage()
    key = page.processed_storage_key or page.original_storage_key
    image = await storage.read(key)

    submission = await db.get(Submission, page.submission_id)
    exam = await db.get(Exam, submission.exam_id) if submission is not None else None
    cost_service.assert_provider_allowed(exam, provider.name)
    await cost_service.assert_budget(
        db,
        exam_id=exam.id if exam is not None else None,
        batch_id=submission.batch_id if submission is not None else None,
    )

    import time

    started = time.perf_counter()
    raw_result = await provider.transcribe_page(
        image,
        page_number=page.page_number,
        prompt_version=CURRENT_OCR_PROMPT_VERSION,
        previous_context=previous_context,
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    result = validate_ocr(raw_result)
    script = await batch_service.script_for_submission(db, page.submission_id) if submission else None
    await cost_service.record_usage(
        db,
        stage="ocr",
        provider=result.provider or provider.name,
        model=result.model or ocr_model,
        prompt_version=result.prompt_version or CURRENT_OCR_PROMPT_VERSION,
        exam_id=exam.id if exam is not None else None,
        batch_id=submission.batch_id if submission is not None else None,
        script_id=script.id if script is not None else None,
        page_id=page.id,
        input_text=(previous_context or "") + f"\n[image bytes={len(image)}]",
        output_text=result.text,
        latency_ms=elapsed_ms,
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.output_tokens,
    )

    # Keep a single current OCR row per page + prompt version + model.
    await db.execute(
        delete(OCRResult).where(
            OCRResult.page_id == page.id,
            OCRResult.prompt_version == CURRENT_OCR_PROMPT_VERSION,
            OCRResult.model == ocr_model,
        )
    )
    db.add(
        OCRResult(
            page_id=page.id,
            provider=result.provider or provider.name,
            model=result.model or ocr_model,
            prompt_version=result.prompt_version or CURRENT_OCR_PROMPT_VERSION,
            text=result.text,
            confidence=result.confidence,
            regions=result.regions,
            # The full structured response (detected answers, diagrams,
            # unreadable regions, review flag) is kept verbatim for
            # segmentation, audit and re-derivation.
            raw_response=result.raw if isinstance(result.raw, dict) else {},
            is_mock=result.is_mock,
            duration_ms=result.duration_ms,
        )
    )
    page.ocr_confidence = result.confidence
    page.status = PageStatus.OCR_DONE
    page.error_message = None
    await db.flush()
    return result.text


async def _release_models(provider: object) -> None:
    """Unload resident models at a stage boundary (8 GB memory discipline).

    Best-effort: an unload failure never fails a completed stage.
    """
    if not settings.ollama_unload_after_stage:
        return
    unload = getattr(provider, "unload_models", None)
    if unload is None:
        return
    try:
        await unload()
    except Exception as exc:  # noqa: BLE001 - unload is advisory only
        logger.warning("Stage-boundary model unload failed: %s", exc)


# --------------------------------------------------------------------------- #
# Stage 1: full submission processing
# --------------------------------------------------------------------------- #
async def process_submission(db: AsyncSession, job: ProcessingJob) -> None:
    submission = (
        await db.execute(
            select(Submission)
            .where(Submission.id == job.submission_id)
            .options(selectinload(Submission.pages))
        )
    ).scalar_one_or_none()
    if submission is None:
        raise ProcessingError("Submission no longer exists.")

    reviewed = (
        await db.execute(
            select(func.count())
            .select_from(Answer)
            .where(Answer.submission_id == submission.id, Answer.is_reviewed.is_(True))
        )
    ).scalar_one()
    if int(reviewed):
        raise ProcessingError(
            "Reviewed answers cannot be reprocessed. Reopen publication before "
            "correcting them.",
            retryable=False,
        )

    content_type = (job.payload or {}).get("content_type") or submission.original_content_type
    submission.status = SubmissionStatus.PROCESSING
    submission.error_message = None
    await db.flush()

    try:
        await _extract_pages(db, submission, content_type or "")
    except DocumentError as exc:
        submission.status = SubmissionStatus.FAILED
        submission.error_message = str(exc)
        await db.flush()
        raise ProcessingError(str(exc)) from exc

    pages = await _load_pages(db, submission.id)
    submission.status = SubmissionStatus.OCR_PROCESSING
    await db.flush()
    await batch_service.mark_script_for_submission(
        db, submission_id=submission.id, target=ScriptStatus.OCR_RUNNING, stage="ocr"
    )

    # Explicit capability checks: a disabled capability or an unreachable
    # inference runtime fails the submission with an actionable message —
    # it never degrades into fabricated results.
    if not settings.ocr_enabled:
        message = "Handwriting recognition is disabled (OCR_ENABLED=false)."
        submission.status = SubmissionStatus.FAILED
        submission.error_message = message
        await db.flush()
        raise ProcessingError(message, retryable=False)

    provider = (
        get_stage_provider("ocr")
        if (settings.ai_ocr_provider or settings.ai_ocr_model)
        else get_provider()
    )
    try:
        await preflight_ai(provider)
    except AIProviderError as exc:
        submission.status = SubmissionStatus.FAILED
        submission.error_message = str(exc)
        await db.flush()
        raise ProcessingError(
            str(exc),
            retryable=exc.retryable,
            kind=exc.kind,
            details=exc.details,
        ) from exc

    processed = 0
    failed_pages: list[int] = []
    first_ai_error: str | None = None
    for page in pages:
        try:
            await _preprocess_and_store(page)
            await db.flush()
            previous_context = await _previous_page_context(db, pages, page)
            await _transcribe_page(db, page, previous_context=previous_context)
            await db.flush()
            processed += 1
        except AIProviderError as exc:
            # One bad page must not kill the batch — but a runtime that cannot
            # serve *any* page (down / model missing / misconfigured) aborts.
            logger.warning(
                "AI error on page %s of %s: %s", page.page_number, submission.id, exc
            )
            page.status = PageStatus.FAILED
            page.error_message = str(exc)[:500]
            failed_pages.append(page.page_number)
            first_ai_error = first_ai_error or str(exc)
            submission.processed_page_count = processed
            await db.flush()
            if _fatal_ai_error(exc):
                submission.status = SubmissionStatus.FAILED
                submission.error_message = str(exc)
                await db.flush()
                raise ProcessingError(
                    str(exc),
                    retryable=exc.retryable,
                    kind=exc.kind,
                    details=exc.details,
                ) from exc
            continue
        except Exception as exc:  # one bad page must not kill the batch
            logger.warning("Page %s of %s failed: %s", page.page_number, submission.id, exc)
            page.status = PageStatus.FAILED
            page.error_message = str(exc)[:500]
            failed_pages.append(page.page_number)
            await db.flush()

        submission.processed_page_count = processed
        await db.flush()

    if processed == 0:
        submission.status = SubmissionStatus.FAILED
        submission.error_message = (
            first_ai_error or "No pages could be processed. Check the scan quality."
        )
        await db.flush()
        raise ProcessingError(submission.error_message)

    submission.processing_meta = {
        **(submission.processing_meta or {}),
        "failed_pages": failed_pages,
        "ocr_prompt_version": CURRENT_OCR_PROMPT_VERSION,
    }
    await db.flush()
    await batch_service.mark_script_for_submission(
        db,
        submission_id=submission.id,
        target=ScriptStatus.OCR_COMPLETE,
        stage="ocr_complete",
        detail={"failed_pages": failed_pages},
    )

    # Stage boundary: the OCR (vision) model is done for this submission —
    # unload it so the evaluation model can load into the same memory.
    await _release_models(provider)

    # Continue the chain.
    await job_service.enqueue(
        db,
        job_type=JobType.SEGMENT_ANSWERS,
        submission_id=submission.id,
    )
    await db.flush()
    await job_service.notify_pending()


# --------------------------------------------------------------------------- #
# Stage 2: segmentation
# --------------------------------------------------------------------------- #
async def _load_pages(db: AsyncSession, submission_id: uuid.UUID) -> list[SubmissionPage]:
    return list(
        (
            await db.execute(
                select(SubmissionPage)
                .where(SubmissionPage.submission_id == submission_id)
                .order_by(SubmissionPage.page_number)
            )
        ).scalars().all()
    )


async def segment_answers_job(db: AsyncSession, job: ProcessingJob) -> None:
    submission = (
        await db.execute(select(Submission).where(Submission.id == job.submission_id))
    ).scalar_one_or_none()
    if submission is None:
        raise ProcessingError("Submission no longer exists.")

    await batch_service.mark_script_for_submission(
        db, submission_id=submission.id, target=ScriptStatus.SEGMENTING, stage="segment"
    )
    pages = await _load_pages(db, submission.id)
    questions = list(
        (
            await db.execute(
                select(Question)
                .where(Question.exam_id == submission.exam_id)
                .options(selectinload(Question.criteria))
                .order_by(Question.order_index, Question.number)
            )
        ).scalars().all()
    )
    if not questions:
        submission.status = SubmissionStatus.FAILED
        submission.error_message = "This examination has no questions defined."
        await db.flush()
        raise ProcessingError("Exam has no questions.")

    pages_ocr: list[dict] = []
    for page in pages:
        ocr = (
            await db.execute(
                select(OCRResult)
                .where(OCRResult.page_id == page.id)
                .order_by(OCRResult.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        raw = ocr.raw_response if ocr is not None and isinstance(ocr.raw_response, dict) else {}
        pages_ocr.append(
            {
                "page_id": str(page.id),
                "page_number": page.page_number,
                "text": ocr.text if ocr else "",
                "regions": ocr.regions if ocr else [],
                "confidence": ocr.confidence if ocr else None,
                # Structure the vision model located on this page (question
                # numbers, continuation flags, regions, uncertain segments).
                "detected_answers": raw.get("detected_answers") or [],
                "manual_review_required": bool(raw.get("manual_review_required")),
            }
        )

    import os
    if os.environ.get("CHECKR_DEBUG_SEG"):
        print("DEBUG_SEG_PAGES", [(p["page_number"], repr(p["text"][:100])) for p in pages_ocr])
    segmentation = segment_answers(
        pages_ocr, known_question_numbers=[q.number for q in questions]
    )
    if os.environ.get("CHECKR_DEBUG_SEG"):
        print("DEBUG_SEG_ANSWERS", {k: repr(v.transcription[:100]) for k, v in segmentation["answers"].items()})
    detected: dict[int, Any] = segmentation["answers"]

    # Rebuild answers for this submission from scratch (idempotent re-run).
    existing = (
        await db.execute(select(Answer).where(Answer.submission_id == submission.id))
    ).scalars().all()
    if any(answer.is_reviewed for answer in existing):
        raise ProcessingError(
            "Reviewed answers cannot be regenerated. Reopen publication first.",
            retryable=False,
        )
    for answer in existing:
        await db.delete(answer)
    await db.flush()

    page_id_by_number = {page.page_number: page for page in pages}
    page_id_by_id = {str(page.id): page for page in pages}

    for index, question in enumerate(questions):
        block = detected.get(question.number)
        transcription = block.transcription if block else ""
        ocr_conf = block.confidence if block else None
        uncertain = bool(block.boundary_uncertain) if block else True
        # A page the model flagged as needing manual review keeps its answers
        # in the "verify by hand" state even when the text looked readable.
        source_pages = block.page_numbers if block else []
        needs_manual = any(
            p.get("manual_review_required")
            for p in pages_ocr
            if int(p.get("page_number", 0)) in source_pages
        )

        answer = Answer(
            submission_id=submission.id,
            question_id=question.id,
            order_index=index,
            status=AnswerStatus.PENDING,
            transcription=transcription or None,
            ocr_confidence=ocr_conf,
            max_marks=question.max_marks,
            is_handwriting_uncertain=uncertain or needs_manual,
            detection_meta={
                "has_content": bool(transcription.strip()),
                "source_pages": source_pages,
                "sub_questions": list(block.sub_labels) if block else [],
                "uncertain_segments": list(block.uncertain_segments) if block else [],
                "detected_by_model": bool(block.detected_by_model) if block else False,
                "unresolved_continuation": bool(block.unresolved_continuation) if block else False,
                "manual_review_required": needs_manual,
            },
        )
        if not transcription.strip():
            answer.is_flagged = True
            answer.flag_reason = "No answer was detected for this question. Verify manually."
        db.add(answer)
        await db.flush()

        if block:
            for region in block.regions:
                page = resolve_region_page(
                    region,
                    pages_by_id=page_id_by_id,
                    pages_by_number=page_id_by_number,
                )
                if page is None:
                    # No resolvable page reference: drop the region rather than
                    # inventing an association with the first page.
                    continue
                db.add(
                    AnswerRegion(
                        answer_id=answer.id,
                        page_id=page.id,
                        x0=float(region.get("x0", 0.0)),
                        y0=float(region.get("y0", 0.0)),
                        x1=float(region.get("x1", 1.0)),
                        y1=float(region.get("y1", 1.0)),
                        label=(region.get("text") or "")[:120] or None,
                        confidence=region.get("confidence") or ocr_conf,
                    )
                )
        await db.flush()

    submission.status = SubmissionStatus.ANSWERS_DETECTED
    await result_service.recompute_submission_totals(db, submission)
    await batch_service.mark_script_for_submission(
        db, submission_id=submission.id, target=ScriptStatus.EVALUATION_RUNNING, stage="evaluate"
    )

    await job_service.enqueue(
        db,
        job_type=JobType.EVALUATE_SUBMISSION,
        submission_id=submission.id,
        payload={"force": False},
    )
    await db.flush()
    await job_service.notify_pending()


# --------------------------------------------------------------------------- #
# Stage 3: evaluation
# --------------------------------------------------------------------------- #
async def evaluate_submission(db: AsyncSession, job: ProcessingJob) -> None:
    submission = (
        await db.execute(select(Submission).where(Submission.id == job.submission_id))
    ).scalar_one_or_none()
    if submission is None:
        raise ProcessingError("Submission no longer exists.")

    force = bool((job.payload or {}).get("force"))
    answers = list(
        (
            await db.execute(
                select(Answer)
                .where(Answer.submission_id == submission.id)
                .options(selectinload(Answer.question).selectinload(Question.criteria))
                .order_by(Answer.order_index)
            )
        ).scalars().all()
    )

    # Explicit capability checks before touching any answer (see preflight_ai).
    if not settings.evaluation_enabled:
        message = "AI evaluation is disabled (EVALUATION_ENABLED=false)."
        submission.status = SubmissionStatus.FAILED
        submission.error_message = message
        await db.flush()
        raise ProcessingError(message, retryable=False)
    try:
        await preflight_ai(
            get_stage_provider("evaluation")
            if (settings.ai_evaluation_provider or settings.ai_evaluation_model)
            else None
        )
    except AIProviderError as exc:
        submission.status = SubmissionStatus.FAILED
        submission.error_message = str(exc)
        await db.flush()
        raise ProcessingError(
            str(exc),
            retryable=exc.retryable,
            kind=exc.kind,
            details=exc.details,
        ) from exc

    submission.status = SubmissionStatus.AI_EVALUATING
    await db.flush()
    await batch_service.mark_script_for_submission(
        db, submission_id=submission.id, target=ScriptStatus.EVALUATION_RUNNING, stage="evaluate"
    )

    evaluated = 0
    failures = 0
    first_answer_error: str | None = None
    for answer in answers:
        if answer.is_reviewed:
            continue
        if answer.ai_score is not None and not force:
            continue
        try:
            # A failed answer must not discard successful answers, usage rows
            # or audit entries from the same transaction.
            async with db.begin_nested():
                result = await evaluation_service.evaluate_answer(
                    db, answer=answer, question=answer.question, force=force
                )
            if result is not None:
                evaluated += 1
            elif answer.status == AnswerStatus.FAILED:
                failures += 1
                first_answer_error = (
                    first_answer_error or answer.error_message or "Evaluation failed."
                )
        except AIProviderError as exc:
            logger.warning("Evaluation error for answer %s: %s", answer.id, exc)
            failures += 1
            first_answer_error = first_answer_error or str(exc)
            submission = (
                await db.execute(select(Submission).where(Submission.id == job.submission_id))
            ).scalar_one()
            if _fatal_ai_error(exc):
                # The runtime itself is unusable; every remaining answer would
                # fail the same way. Stop and surface the actionable message.
                submission.status = SubmissionStatus.FAILED
                submission.error_message = str(exc)
                await db.flush()
                raise ProcessingError(
                    str(exc),
                    retryable=exc.retryable,
                    kind=exc.kind,
                    details=exc.details,
                ) from exc
        except Exception as exc:  # keep going; surface at the end
            logger.warning("Evaluation error for answer %s: %s", answer.id, exc)
            failures += 1
            first_answer_error = first_answer_error or str(exc)
            submission = (
                await db.execute(select(Submission).where(Submission.id == job.submission_id))
            ).scalar_one()
        await db.flush()

    submission = (
        await db.execute(select(Submission).where(Submission.id == job.submission_id))
    ).scalar_one()
    await result_service.recompute_submission_totals(db, submission)

    any_evaluated = any(a.ai_score is not None for a in answers)
    if any_evaluated:
        submission.status = SubmissionStatus.READY_FOR_REVIEW
        submission.error_message = None
        await batch_service.mark_script_for_submission(
            db, submission_id=submission.id, target=ScriptStatus.EVALUATION_COMPLETE, stage="evaluate"
        )
        await batch_service.mark_script_for_submission(
            db, submission_id=submission.id, target=ScriptStatus.READY_FOR_REVIEW, stage="evaluate"
        )
    elif failures:
        submission.status = SubmissionStatus.FAILED
        submission.error_message = (
            first_answer_error
            or "AI evaluation failed for every answer. See job logs."
        )
        await batch_service.mark_script_exception(
            db,
            submission_id=submission.id,
            stage="evaluate",
            code="evaluation_failed",
            message=submission.error_message,
        )
    await db.flush()

    # Stage boundary: evaluation is over — release the model's memory.
    await _release_models(get_provider())


async def evaluate_answer_job(db: AsyncSession, job: ProcessingJob) -> None:
    answer = (
        await db.execute(
            select(Answer)
            .where(Answer.id == job.answer_id)
            .options(selectinload(Answer.question).selectinload(Question.criteria))
        )
    ).scalar_one_or_none()
    if answer is None:
        raise ProcessingError("Answer no longer exists.")

    force = bool((job.payload or {}).get("force", True))
    result = await evaluation_service.evaluate_answer(
        db, answer=answer, question=answer.question, force=force
    )
    await _release_models(get_provider())
    submission = (
        await db.execute(select(Submission).where(Submission.id == answer.submission_id))
    ).scalar_one()
    if result is None and answer.status == AnswerStatus.FAILED:
        submission.status = SubmissionStatus.FAILED
        submission.error_message = answer.error_message or "Evaluation failed."
        await batch_service.mark_script_exception(
            db,
            submission_id=answer.submission_id,
            stage="evaluate",
            code="evaluation_failed",
            message=submission.error_message,
        )
    await result_service.recompute_submission_totals(db, submission)


# --------------------------------------------------------------------------- #
# Per-page repair
# --------------------------------------------------------------------------- #
async def preprocess_page_job(db: AsyncSession, job: ProcessingJob) -> None:
    page = (
        await db.execute(select(SubmissionPage).where(SubmissionPage.id == job.page_id))
    ).scalar_one_or_none()
    if page is None:
        raise ProcessingError("Page no longer exists.")
    await _preprocess_and_store(page)
    page.error_message = None
    await db.flush()
    pages = await _load_pages(db, page.submission_id)
    previous_context = await _previous_page_context(db, pages, page)
    await _transcribe_page(db, page, force=True, previous_context=previous_context)
    await db.flush()
    await _release_models(get_provider())
    await job_service.enqueue(
        db, job_type=JobType.SEGMENT_ANSWERS, submission_id=page.submission_id
    )
    await db.flush()
    await job_service.notify_pending()


async def ocr_page_job(db: AsyncSession, job: ProcessingJob) -> None:
    page = (
        await db.execute(select(SubmissionPage).where(SubmissionPage.id == job.page_id))
    ).scalar_one_or_none()
    if page is None:
        raise ProcessingError("Page no longer exists.")
    pages = await _load_pages(db, page.submission_id)
    previous_context = await _previous_page_context(db, pages, page)
    await _transcribe_page(db, page, force=True, previous_context=previous_context)
    await db.flush()
    await _release_models(get_provider())
    await job_service.enqueue(
        db, job_type=JobType.SEGMENT_ANSWERS, submission_id=page.submission_id
    )
    await db.flush()
    await job_service.notify_pending()


async def generate_result(db: AsyncSession, job: ProcessingJob) -> None:
    submission = (
        await db.execute(select(Submission).where(Submission.id == job.submission_id))
    ).scalar_one_or_none()
    if submission is None:
        raise ProcessingError("Submission no longer exists.")
    await result_service.recompute_submission_totals(db, submission)


async def extract_rubric_job(db: AsyncSession, job: ProcessingJob) -> None:
    """Worker entry point for official-paper rubric extraction."""
    from app.services import rubric_extraction_service

    extraction_id = (job.payload or {}).get("extraction_id")
    if not extraction_id:
        raise ProcessingError("Rubric extraction job is missing extraction_id.")
    await rubric_extraction_service.process_extraction(
        db, uuid.UUID(str(extraction_id))
    )


# --------------------------------------------------------------------------- #
# Registry consumed by the worker
# --------------------------------------------------------------------------- #
HANDLERS: dict[JobType, Callable[[AsyncSession, ProcessingJob], Awaitable[None]]] = {
    JobType.PROCESS_SUBMISSION: process_submission,
    JobType.SEGMENT_ANSWERS: segment_answers_job,
    JobType.EVALUATE_SUBMISSION: evaluate_submission,
    JobType.EVALUATE_ANSWER: evaluate_answer_job,
    JobType.PREPROCESS_PAGE: preprocess_page_job,
    JobType.OCR_PAGE: ocr_page_job,
    JobType.GENERATE_RESULT: generate_result,
    JobType.EXTRACT_RUBRIC: extract_rubric_job,
}
