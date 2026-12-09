"""Rubric extraction from official question papers and answer keys.

Extraction is a drafting workflow. The model response is stored on a
``rubric_extractions`` row and validated; nothing is written to ``questions`` or
``marking_criteria`` until an exam-cell user explicitly applies the draft.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import uuid
from decimal import Decimal
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.ai.base import AIProviderError
from app.ai.factory import get_provider, get_stage_provider
from app.core.config import settings
from app.core.logging import get_logger
from app.db.enums import (
    JobType,
    QuestionType,
    RubricExtractionStatus,
    RubricStatus,
)
from app.models.exam import Exam, MarkingCriterion, Question
from app.models.governance import RubricExtraction, RubricVersion
from app.models.user import User
from app.prompts import rubric_extraction_v1
from app.schemas.extraction import (
    ExtractionValidation,
    RubricDraft,
    SourceReference,
)
from app.services import audit_service, cost_service, job_service, paper_service, rubric_service

logger = get_logger(__name__)

_UNSUPPORTED_RE = re.compile(r"\b(diagram|table|figure|graph|equation|image)\b", re.I)


class ExtractionError(Exception):
    pass


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def start_extraction(
    db: AsyncSession, *, exam: Exam, actor: User
) -> RubricExtraction:
    if not exam.question_paper_storage_key:
        raise ExtractionError("Upload the official question paper before extracting.")
    if exam.rubric_status != RubricStatus.DRAFT:
        raise ExtractionError("The rubric is locked. Create a new version before extracting.")
    extraction = RubricExtraction(
        exam_id=exam.id,
        status=RubricExtractionStatus.QUEUED,
        source_document_ids=[
            item
            for item in (
                {
                    "document": "question_paper",
                    "storage_key": exam.question_paper_storage_key,
                },
                (
                    {
                        "document": "answer_key",
                        "storage_key": exam.answer_key_storage_key,
                    }
                    if exam.answer_key_storage_key
                    else None
                ),
            )
            if item is not None
        ],
        created_by_id=actor.id,
    )
    db.add(extraction)
    await db.flush()
    await job_service.enqueue(
        db,
        job_type=JobType.EXTRACT_RUBRIC,
        payload={"extraction_id": str(extraction.id)},
    )
    await audit_service.record(
        db,
        action="exam.rubric.extraction_started",
        entity_type="rubric_extraction",
        actor=actor,
        entity_id=extraction.id,
        description="Started official-paper rubric extraction.",
        new_value={"exam_id": str(exam.id)},
        institution_id=exam.institution_id,
    )
    await db.flush()
    await job_service.notify_pending()
    return extraction


async def list_extractions(db: AsyncSession, exam_id: uuid.UUID) -> list[RubricExtraction]:
    return list(
        (
            await db.execute(
                select(RubricExtraction)
                .where(RubricExtraction.exam_id == exam_id)
                .order_by(RubricExtraction.created_at.desc())
            )
        )
        .scalars()
        .all()
    )


async def get_extraction(
    db: AsyncSession, extraction_id: uuid.UUID, *, exam_id: uuid.UUID | None = None
) -> RubricExtraction | None:
    stmt = select(RubricExtraction).where(RubricExtraction.id == extraction_id)
    if exam_id is not None:
        stmt = stmt.where(RubricExtraction.exam_id == exam_id)
    return (await db.execute(stmt)).scalar_one_or_none()


async def process_extraction(
    db: AsyncSession, extraction_id: uuid.UUID, *, provider: object | None = None
) -> RubricExtraction:
    extraction = await get_extraction(db, extraction_id)
    if extraction is None:
        raise ExtractionError("Extraction not found.")
    if extraction.status in {
        RubricExtractionStatus.APPLIED,
        RubricExtractionStatus.DISCARDED,
        RubricExtractionStatus.DRAFT_READY,
    }:
        return extraction

    exam = await db.get(Exam, extraction.exam_id)
    if exam is None:
        raise ExtractionError("Examination not found.")

    try:
        extraction.status = RubricExtractionStatus.EXTRACTING
        await db.flush()

        text_provider = provider or get_stage_provider("evaluation")
        ocr_provider = provider or (
            get_stage_provider("ocr")
            if (settings.ai_ocr_provider or settings.ai_ocr_model)
            else get_provider()
        )
        await _preflight(text_provider)
        cost_service.assert_provider_allowed(exam, getattr(text_provider, "name", "unknown"))
        await cost_service.assert_budget(
            db, exam_id=exam.id, batch_id=None
        )

        qp_pages, qp_ocr = await _document_pages(
            db,
            exam=exam,
            kind="question_paper",
            provider=ocr_provider,
            allow_ocr=True,
        )
        ak_pages: list[str] = []
        ak_ocr = False
        if exam.answer_key_storage_key:
            ak_pages, ak_ocr = await _document_pages(
                db,
                exam=exam,
                kind="answer_key",
                provider=ocr_provider,
                allow_ocr=True,
            )

        extraction.status = RubricExtractionStatus.PARSING
        await db.flush()
        system = rubric_extraction_v1.SYSTEM
        user = rubric_extraction_v1.build(qp_pages, ak_pages)
        started = __import__("time").perf_counter()
        try:
            raw = await text_provider.extract_rubric(system=system, user=user)
        except AIProviderError:
            raise
        except Exception as exc:  # provider adapter bug / malformed transport
            raise AIProviderError(
                f"Rubric extraction provider failed: {exc}", retryable=False, kind="bad_response"
            ) from exc
        elapsed_ms = int((__import__("time").perf_counter() - started) * 1000)

        extraction.provider = getattr(text_provider, "name", None)
        extraction.model = getattr(text_provider, "evaluation_model", None) or getattr(
            text_provider, "model", None
        )
        extraction.prompt_version = rubric_extraction_v1.PROMPT_VERSION
        extraction.raw_response = raw if isinstance(raw, dict) else {}
        await cost_service.record_usage(
            db,
            stage="rubric_extraction",
            provider=extraction.provider or "unknown",
            model=extraction.model or "unknown",
            prompt_version=rubric_extraction_v1.PROMPT_VERSION,
            exam_id=exam.id,
            input_text=user,
            output_text=json.dumps(raw, default=str),
            latency_ms=elapsed_ms,
        )
        if qp_ocr or ak_ocr:
            extraction.warnings = list(extraction.warnings or []) + [
                "Some source pages were read by OCR; verify the extracted text against the scan."
            ]

        extraction.status = RubricExtractionStatus.VALIDATING
        await db.flush()
        draft, validation = validate_raw(
            raw,
            question_paper_pages=qp_pages,
            answer_key_pages=ak_pages,
            source_total_marks=None,
        )
        if not draft.questions:
            raise ExtractionError("The parser returned no questions.")
        extraction.parsed_json = {
            "draft": draft.model_dump(),
            "validation": validation.model_dump(),
        }
        extraction.warnings = _all_warnings(draft, validation)
        extraction.confidence = _confidence(draft)
        extraction.error = None
        extraction.status = RubricExtractionStatus.DRAFT_READY
        await db.flush()
        await audit_service.record(
            db,
            action="exam.rubric.draft_ready",
            entity_type="rubric_extraction",
            actor=None,
            entity_id=extraction.id,
            description=(
                f"Rubric draft ready with {len(draft.questions)} question(s); "
                f"{len(extraction.warnings)} warning(s)."
            ),
            new_value={
                "questions": len(draft.questions),
                "valid": validation.valid,
                "requires_override": validation.requires_override,
            },
            institution_id=exam.institution_id,
        )
        return extraction
    except Exception as exc:
        extraction.status = RubricExtractionStatus.FAILED
        extraction.error = str(exc)[:4000]
        await db.flush()
        await audit_service.record(
            db,
            action="exam.rubric.extraction_failed",
            entity_type="rubric_extraction",
            actor=None,
            entity_id=extraction.id,
            description=f"Rubric extraction failed: {str(exc)[:500]}",
            institution_id=exam.institution_id,
        )
        logger.warning("Rubric extraction %s failed: %s", extraction.id, exc)
        return extraction


async def _preflight(provider: object) -> None:
    checker = getattr(provider, "require_available", None)
    if callable(checker):
        await checker()


async def _document_pages(
    db: AsyncSession,
    *,
    exam: Exam,
    kind: str,
    provider: object,
    allow_ocr: bool,
) -> tuple[list[str], bool]:
    data, content_type, filename = await paper_service.read_paper(exam, kind)
    if content_type == "application/pdf" or data.startswith(b"%PDF-"):
        return await _pdf_pages(
            db, exam=exam, data=data, provider=provider, allow_ocr=allow_ocr, kind=kind
        )
    if not allow_ocr:
        raise ExtractionError(f"{kind} is an image and OCR is unavailable.")
    text = await _ocr_image(db, exam=exam, image=data, provider=provider, kind=kind)
    return [text], True


async def _pdf_pages(
    db: AsyncSession,
    *,
    exam: Exam,
    data: bytes,
    provider: object,
    allow_ocr: bool,
    kind: str,
) -> tuple[list[str], bool]:
    import pymupdf as fitz

    pages: list[str] = []
    used_ocr = False
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise ExtractionError(f"Could not open {kind} PDF: {exc}") from exc
    try:
        for index, page in enumerate(doc, start=1):
            text = (page.get_text("text") or "").strip()
            if len(text) < 20:
                if not allow_ocr:
                    raise ExtractionError(
                        f"{kind} page {index} has no usable text and OCR is unavailable."
                    )
                pix = page.get_pixmap(dpi=200)
                text = await _ocr_image(
                    db,
                    exam=exam,
                    image=pix.tobytes("png"),
                    provider=provider,
                    kind=kind,
                )
                used_ocr = True
            pages.append(text)
    finally:
        doc.close()
    if not any(page.strip() for page in pages):
        raise ExtractionError(f"{kind} produced no usable text.")
    return pages, used_ocr


async def _ocr_image(
    db: AsyncSession, *, exam: Exam, image: bytes, provider: object, kind: str
) -> str:
    transcribe = getattr(provider, "transcribe_page", None)
    if not callable(transcribe):
        raise ExtractionError("The configured provider cannot OCR scanned pages.")
    cost_service.assert_provider_allowed(exam, getattr(provider, "name", "unknown"))
    await cost_service.assert_budget(db, exam_id=exam.id, batch_id=None)
    started = __import__("time").perf_counter()
    result = await transcribe(
        image,
        page_number=1,
        prompt_version="handwriting_v3",
        previous_context=None,
    )
    elapsed_ms = int((__import__("time").perf_counter() - started) * 1000)
    await cost_service.record_usage(
        db,
        stage=f"rubric_{kind}_ocr",
        provider=result.provider or getattr(provider, "name", "unknown"),
        model=result.model or getattr(provider, "model", "unknown"),
        prompt_version=result.prompt_version or "handwriting_v3",
        exam_id=exam.id,
        input_text=f"[image bytes={len(image)}]",
        output_text=result.text,
        latency_ms=elapsed_ms,
    )
    return (result.text or "").strip()


def validate_raw(
    raw: dict[str, Any],
    *,
    question_paper_pages: list[str],
    answer_key_pages: list[str],
    source_total_marks: float | None = None,
    check_sources: bool = True,
) -> tuple[RubricDraft, ExtractionValidation]:
    try:
        draft = RubricDraft.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        raise ExtractionError(
            "Parser output failed schema validation: "
            f"{first.get('loc', ['?'])} {first.get('msg', '')}"
        ) from exc

    page_text = _page_text_map(question_paper_pages, answer_key_pages)
    warnings: list[str] = list(draft.warnings)
    qp_numbers = {
        _base_number(question.number)
        for question in draft.questions
        if question.source.document == "question_paper"
    }
    if not qp_numbers:
        qp_numbers = {_base_number(question.number) for question in draft.questions}

    seen: set[str] = set()
    for question in draft.questions:
        label = f"Q{question.number}"
        question.confidence = _clamp(question.confidence)
        if question.confidence < 0.6:
            warnings.append(f"{label}: low extraction confidence ({question.confidence:.2f}).")
        if question.max_marks <= 0:
            warnings.append(f"{label}: maximum marks are missing or non-positive.")
        base = _base_number(question.number)
        if base in seen:
            warnings.append(f"{label}: duplicate question number.")
        seen.add(base)
        if question.source.document == "answer_key" and base not in qp_numbers:
            warnings.append(f"{label}: answer-key number does not match the question paper.")
        if check_sources and not _source_found(question.source, page_text):
            warnings.append(
                f"{label}: source excerpt was not found verbatim on the cited page."
            )
            question.confidence = min(question.confidence, 0.55)
        if not question.criteria:
            warnings.append(f"{label}: no criterion-level marking rows were found.")
        else:
            if (
                len(question.criteria) == 1
                and abs(question.criteria[0].max_marks - question.max_marks) <= 0.01
            ):
                warnings.append(
                    f"{label}: only a whole-question criterion was found; no "
                    "criterion-level split was supplied by the source."
                )
            criteria_sum = sum(c.max_marks for c in question.criteria)
            if abs(criteria_sum - question.max_marks) > 0.01:
                warnings.append(
                    f"{label}: criteria sum {criteria_sum:g} does not equal maximum "
                    f"{question.max_marks:g}; not adjusted."
                )
            for criterion in question.criteria:
                if criterion.max_marks <= 0:
                    warnings.append(f"{label}: criterion '{criterion.description}' has non-positive marks.")
                if criterion.source is None:
                    warnings.append(
                        f"{label}: criterion '{criterion.description}' has no source reference."
                    )
                elif check_sources and not _source_found(criterion.source, page_text):
                    warnings.append(
                        f"{label}: criterion '{criterion.description}' source excerpt "
                        "was not found verbatim on the cited page."
                    )
        if _UNSUPPORTED_RE.search(question.text) and not any(
            "diagram" in w.lower()
            or "table" in w.lower()
            or "figure" in w.lower()
            or "equation" in w.lower()
            for w in question.warnings
        ):
            warnings.append(
                f"{label}: mentions a diagram/table/equation/image; verify the source "
                "because non-text content cannot be represented faithfully."
            )
        warnings.extend(question.warnings)

    if draft.selection_rules:
        warnings.append(
            "Choice rules are present; total marks cannot be computed as if every "
            "question were mandatory."
        )

    computed_total = sum(question.max_marks for question in draft.questions)
    stated_total = source_total_marks if source_total_marks is not None else draft.exam.total_marks
    if (
        not draft.selection_rules
        and stated_total is not None
        and abs(computed_total - stated_total) > 0.01
    ):
        warnings.append(
            f"Question totals sum to {computed_total:g}, but the source states "
            f"{stated_total:g}."
        )

    warnings = list(dict.fromkeys(warnings))
    validation = ExtractionValidation(
        valid=True,
        requires_override=bool(warnings),
        question_count=len(draft.questions),
        computed_total_marks=computed_total,
        warnings=warnings,
    )
    return draft, validation


def _page_text_map(qp_pages: list[str], ak_pages: list[str]) -> dict[tuple[str, int], str]:
    out: dict[tuple[str, int], str] = {}
    for index, text in enumerate(qp_pages, start=1):
        out[("question_paper", index)] = text
    for index, text in enumerate(ak_pages, start=1):
        out[("answer_key", index)] = text
    return out


def _source_found(source: SourceReference, page_text: dict[tuple[str, int], str]) -> bool:
    if not source.excerpt.strip():
        return False
    text = page_text.get((source.document, source.page), "")
    return source.excerpt.strip() in text


def _base_number(value: str) -> str:
    match = re.match(r"\s*(\d+)", str(value))
    return match.group(1) if match else str(value).strip()


def _clamp(value: float) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def _confidence(draft: RubricDraft) -> float | None:
    if not draft.questions:
        return None
    return round(sum(_clamp(q.confidence) for q in draft.questions) / len(draft.questions), 3)


def _all_warnings(draft: RubricDraft, validation: ExtractionValidation) -> list[str]:
    values = list(validation.warnings)
    for question in draft.questions:
        values.extend(question.warnings)
    return list(dict.fromkeys(values))


async def update_draft(
    db: AsyncSession,
    *,
    extraction: RubricExtraction,
    draft: RubricDraft,
    actor: User,
) -> RubricExtraction:
    if extraction.status != RubricExtractionStatus.DRAFT_READY:
        raise ExtractionError("Only a ready draft can be edited.")
    validated, validation = validate_raw(
        draft.model_dump(),
        question_paper_pages=[],
        answer_key_pages=[],
        source_total_marks=None,
        check_sources=False,
    )
    extraction.parsed_json = {
        "draft": validated.model_dump(),
        "validation": validation.model_dump(),
    }
    extraction.warnings = _all_warnings(validated, validation)
    extraction.confidence = _confidence(validated)
    await db.flush()
    await audit_service.record(
        db,
        action="exam.rubric.draft_edited",
        entity_type="rubric_extraction",
        actor=actor,
        entity_id=extraction.id,
        description="Exam cell edited a rubric extraction draft.",
        institution_id=None,
    )
    return extraction


async def discard_extraction(
    db: AsyncSession, *, extraction: RubricExtraction, actor: User
) -> RubricExtraction:
    if extraction.status == RubricExtractionStatus.APPLIED:
        raise ExtractionError("An applied extraction cannot be discarded.")
    extraction.status = RubricExtractionStatus.DISCARDED
    await db.flush()
    await audit_service.record(
        db,
        action="exam.rubric.discarded",
        entity_type="rubric_extraction",
        actor=actor,
        entity_id=extraction.id,
        description="Discarded a rubric extraction draft.",
    )
    return extraction


async def apply_extraction(
    db: AsyncSession,
    *,
    extraction: RubricExtraction,
    actor: User,
    accept_warnings: bool,
    replace_existing: bool,
) -> ExtractionValidation:
    if extraction.status != RubricExtractionStatus.DRAFT_READY:
        raise ExtractionError("Only a ready draft can be applied.")
    exam = (
        await db.execute(
            select(Exam)
            .where(Exam.id == extraction.exam_id)
            .options(
                selectinload(Exam.questions).selectinload(Question.criteria),
                selectinload(Exam.submissions),
            )
        )
    ).scalar_one_or_none()
    if exam is None:
        raise ExtractionError("Examination not found.")
    if exam.rubric_status != RubricStatus.DRAFT:
        raise ExtractionError("The rubric is locked; create a new version first.")
    if exam.submissions:
        raise ExtractionError("Cannot replace the rubric while scripts are attached to this exam.")

    validation = ExtractionValidation.model_validate(
        (extraction.parsed_json or {}).get("validation") or {}
    )
    if not validation.valid:
        raise ExtractionError("The draft has fatal validation errors and cannot be applied.")
    if validation.requires_override and not accept_warnings:
        raise ExtractionError("This draft has warnings; explicitly accept them before applying.")

    draft = RubricDraft.model_validate((extraction.parsed_json or {}).get("draft") or {})
    if not draft.questions:
        raise ExtractionError("The draft contains no questions.")

    if exam.questions and not replace_existing:
        raise ExtractionError(
            "This examination already has questions. Confirm Replace draft to apply."
        )

    if exam.questions:
        # Preserve the previous live draft as a history snapshot. The new draft
        # gets the next version number; locking later creates a fresh snapshot.
        existing_versions = list(
            (
                await db.execute(
                    select(RubricVersion).where(RubricVersion.exam_id == exam.id)
                )
            ).scalars().all()
        )
        next_version = max(
            [exam.rubric_version or 0]
            + [version.version for version in existing_versions]
        ) + 1
        snapshot = rubric_service.snapshot_exam(exam)
        db.add(
            RubricVersion(
                exam_id=exam.id,
                version=next_version,
                status=RubricStatus.SUPERSEDED,
                snapshot=snapshot,
                checksum=rubric_service.checksum(snapshot),
                created_by_id=actor.id,
            )
        )
        exam.rubric_version = next_version + 1
        for question in list(exam.questions):
            await db.delete(question)
        await db.flush()

    total = Decimal("0")
    for index, item in enumerate(draft.questions):
        base = _base_number(item.number)
        if not base.isdigit():
            raise ExtractionError(f"Question number {item.number!r} is not numeric.")
        max_marks = Decimal(str(item.max_marks))
        if max_marks <= 0:
            raise ExtractionError(f"Question {item.number} has non-positive marks.")
        question = Question(
            exam_id=exam.id,
            number=int(base),
            label=item.number[:20],
            text=item.text or f"Question {item.number}",
            max_marks=max_marks,
            question_type=_question_type(item.question_type),
            expected_answer=item.expected_answer,
            keywords=list(item.keywords or []),
            source_reference=item.source.model_dump(),
            order_index=index,
        )
        db.add(question)
        await db.flush()
        for crit_index, criterion in enumerate(item.criteria):
            db.add(
                MarkingCriterion(
                    question_id=question.id,
                    name=(criterion.description or f"Criterion {crit_index + 1}")[:250],
                    description=criterion.description,
                    max_marks=Decimal(str(criterion.max_marks)),
                    source_reference=(
                        criterion.source.model_dump() if criterion.source else None
                    ),
                    order_index=crit_index,
                )
            )
        total += max_marks

    exam.total_marks = total
    exam.selection_rules = [rule.model_dump() for rule in draft.selection_rules]
    exam.rubric_status = RubricStatus.DRAFT
    exam.locked_at = None
    exam.locked_by_id = None
    extraction.status = RubricExtractionStatus.APPLIED
    extraction.applied_at = _now()
    await db.flush()
    await audit_service.record(
        db,
        action="exam.rubric.applied",
        entity_type="exam",
        actor=actor,
        entity_id=exam.id,
        description=(
            f"Applied extracted rubric draft: {len(draft.questions)} question(s), "
            f"{total:g} marks. Rubric remains unlocked."
        ),
        new_value={
            "extraction_id": str(extraction.id),
            "questions": len(draft.questions),
            "total_marks": float(total),
            "selection_rules": len(draft.selection_rules),
        },
        institution_id=exam.institution_id,
    )
    return validation


def _question_type(value: str) -> QuestionType:
    try:
        return QuestionType(value)
    except ValueError:
        return QuestionType.OTHER
