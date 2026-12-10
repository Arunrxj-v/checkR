"""Rubric extraction from official question papers and answer keys.

Extraction is a drafting workflow. The model response is stored on a
``rubric_extractions`` row and validated; nothing is written to ``questions`` or
``marking_criteria`` until an exam-cell user explicitly applies the draft.

The extraction model is separate from the evaluation model. Long papers fall
back to a two-pass extraction (question list first, answer-key criteria second)
instead of silently truncating the source.
"""

from __future__ import annotations

import datetime as dt
import difflib
import json
import math
import re
import time
import unicodedata
import uuid
from collections import Counter
from decimal import Decimal
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.ai.base import AIProviderError
from app.ai.factory import get_extraction_provider, get_provider, get_stage_provider
from app.core.config import settings
from app.core.logging import get_logger
from app.db.enums import (
    BatchStatus,
    ExamStatus,
    JobStatus,
    JobType,
    QuestionType,
    RubricExtractionStatus,
    RubricStatus,
)
from app.models.answer import Answer
from app.models.batch import BatchScript, ExamBatch
from app.models.evaluation import Evaluation, TeacherReview
from app.models.exam import Exam, MarkingCriterion, Question
from app.models.governance import PublishedResult, RubricExtraction, RubricVersion
from app.models.job import ProcessingJob
from app.models.review import TeacherSubmission
from app.models.submission import Submission
from app.models.user import User
from app.prompts import rubric_extraction_v1, rubric_extraction_v2
from app.schemas.extraction import (
    BatchReplacementInfo,
    ExtractionValidation,
    ReplacementBlocker,
    RubricDraft,
    RubricReplacementPreflight,
    SourceReference,
)
from app.services import audit_service, cost_service, job_service, paper_service, rubric_service

logger = get_logger(__name__)

_UNSUPPORTED_RE = re.compile(r"\b(diagram|table|figure|graph|equation|image)\b", re.I)
_FUZZY_THRESHOLD = 0.92
_HEADER_FOOTER_RATIO = 0.6

#: Curly quotes, dashes and a few typographic characters normalised to ASCII
#: equivalents for matching only. The stored excerpt is never rewritten.
_MATCH_TRANSLATION = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u201f": '"',
        "\u00ab": '"',
        "\u00bb": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2012": "-",
        "\u2212": "-",
        "\u2026": "...",
    }
)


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
        extraction.extraction_mode = "single_pass"
        await db.flush()

        prompt = _prompt_module()
        text_provider = provider or get_extraction_provider()
        ocr_provider = provider or (
            get_stage_provider("ocr")
            if (settings.ai_ocr_provider or settings.ai_ocr_model)
            else get_provider()
        )
        await _preflight(text_provider)
        cost_service.assert_provider_allowed(exam, getattr(text_provider, "name", "unknown"))
        await cost_service.assert_budget(db, exam_id=exam.id, batch_id=None)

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

        # Free RAM before the 8B model starts. OCR/evaluation models must not
        # compete with extraction on the compute host.
        await _release_models(ocr_provider, keep=_provider_model(text_provider))
        prepare = getattr(text_provider, "prepare_extraction", None)
        if callable(prepare):
            await prepare()

        extraction.status = RubricExtractionStatus.PARSING
        await db.flush()

        model = _provider_model(text_provider)
        extraction.provider = getattr(text_provider, "name", None)
        extraction.model = model
        extraction.prompt_version = prompt.PROMPT_VERSION

        budget_chars = _context_char_budget()
        combined_chars = sum(len(page) for page in qp_pages + ak_pages)
        two_pass = (
            prompt.PROMPT_VERSION == rubric_extraction_v2.PROMPT_VERSION
            and bool(ak_pages)
            and combined_chars > budget_chars
        )

        if two_pass:
            extraction.extraction_mode = "two_pass"
            raw_questions = await _extract_once(
                db,
                provider=text_provider,
                exam=exam,
                system=prompt.QUESTIONS_SYSTEM,
                user=prompt.build_questions(qp_pages),
                stage="rubric_extraction_questions",
                prompt_version=prompt.PROMPT_VERSION,
            )
            raw_criteria = await _extract_once(
                db,
                provider=text_provider,
                exam=exam,
                system=prompt.CRITERIA_SYSTEM,
                user=prompt.build_criteria(
                    ak_pages, list(raw_questions.get("questions") or [])
                ),
                stage="rubric_extraction_criteria",
                prompt_version=prompt.PROMPT_VERSION,
            )
            raw = _merge_two_pass(raw_questions, raw_criteria)
            extraction.raw_response = {
                "mode": "two_pass",
                "question_pass": raw_questions,
                "criteria_pass": raw_criteria,
                "merged": raw,
            }
        else:
            raw = await _extract_once(
                db,
                provider=text_provider,
                exam=exam,
                system=prompt.SYSTEM,
                user=prompt.build(qp_pages, ak_pages),
                stage="rubric_extraction",
                prompt_version=prompt.PROMPT_VERSION,
            )
            extraction.raw_response = raw if isinstance(raw, dict) else {}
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
            extraction_mode=extraction.extraction_mode,
            model=model,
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
                "model": model,
                "prompt_version": prompt.PROMPT_VERSION,
                "extraction_mode": extraction.extraction_mode,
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


def _prompt_module():
    version = (
        settings.rubric_extraction_prompt_version
        or rubric_extraction_v2.PROMPT_VERSION
    )
    if version == rubric_extraction_v1.PROMPT_VERSION:
        return rubric_extraction_v1
    if version == rubric_extraction_v2.PROMPT_VERSION:
        return rubric_extraction_v2
    raise ExtractionError(
        f"Unknown RUBRIC_EXTRACTION_PROMPT_VERSION {version!r}; expected "
        f"{rubric_extraction_v1.PROMPT_VERSION} or "
        f"{rubric_extraction_v2.PROMPT_VERSION}."
    )


def _context_char_budget() -> int:
    """Rough character budget for the configured extraction context window.

    Three characters per token is deliberately conservative for exam papers
    (numbers, punctuation and line breaks). The fallback is based on characters
    because the provider abstraction does not expose a tokenizer.
    """
    return max(200, int(settings.rubric_extraction_num_ctx * 3))


def _provider_model(provider: object) -> str | None:
    return getattr(provider, "evaluation_model", None) or getattr(provider, "model", None)


async def _extract_once(
    db: AsyncSession,
    *,
    provider: object,
    exam: Exam,
    system: str,
    user: str,
    stage: str,
    prompt_version: str,
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        raw = await provider.extract_rubric(system=system, user=user, images=[])
    except AIProviderError:
        raise
    except Exception as exc:  # provider adapter bug / malformed transport
        raise AIProviderError(
            f"Rubric extraction provider failed: {exc}",
            retryable=False,
            kind="bad_response",
        ) from exc
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    await cost_service.record_usage(
        db,
        stage=stage,
        provider=getattr(provider, "name", "unknown"),
        model=_provider_model(provider) or "unknown",
        prompt_version=prompt_version,
        exam_id=exam.id,
        input_text=user,
        output_text=json.dumps(raw, default=str),
        latency_ms=elapsed_ms,
    )
    return raw if isinstance(raw, dict) else {}


def _merge_two_pass(
    question_raw: dict[str, Any], criteria_raw: dict[str, Any]
) -> dict[str, Any]:
    """Merge the question-only and answer-key-only passes.

    Unmatched answer-key guidance is reported as a warning and is never turned
    into an invented question. Questions without answer-key guidance keep their
    question-paper source and are flagged for review.
    """
    questions = [dict(item) for item in (question_raw.get("questions") or []) if isinstance(item, dict)]
    criteria_questions = [
        item for item in (criteria_raw.get("questions") or []) if isinstance(item, dict)
    ]
    by_base: dict[str, list[dict]] = {}
    for question in questions:
        by_base.setdefault(_base_number(str(question.get("number") or "")), []).append(
            question
        )

    warnings = list(question_raw.get("warnings") or [])
    warnings.extend(criteria_raw.get("warnings") or [])
    matched: set[int] = set()
    for guidance in criteria_questions:
        base = _base_number(str(guidance.get("number") or ""))
        candidates = by_base.get(base, [])
        if not candidates:
            warnings.append(
                f"Answer-key guidance for Q{guidance.get('number')} did not match "
                "any question-paper question; it was not applied."
            )
            continue
        target = next(
            (
                question
                for question in candidates
                if str(question.get("number")) == str(guidance.get("number"))
            ),
            candidates[0],
        )
        target["expected_answer"] = guidance.get("expected_answer")
        target["keywords"] = guidance.get("keywords") or target.get("keywords") or []
        target["criteria"] = guidance.get("criteria") or []
        guidance_confidence = guidance.get("confidence")
        if guidance_confidence is not None:
            try:
                target["confidence"] = min(
                    float(target.get("confidence") or 0),
                    float(guidance_confidence),
                )
            except (TypeError, ValueError):
                pass
        target_warnings = list(target.get("warnings") or [])
        target_warnings.extend(guidance.get("warnings") or [])
        target["warnings"] = target_warnings
        matched.add(id(target))

    for question in questions:
        if id(question) not in matched:
            warnings.append(
                f"Q{question.get('number')}: no answer-key guidance matched this "
                "question; review its criteria manually."
            )
            question["warnings"] = list(question.get("warnings") or []) + [
                "No answer-key guidance matched this question in the two-pass extraction."
            ]

    return {
        "exam": question_raw.get("exam") or {},
        "questions": questions,
        "selection_rules": question_raw.get("selection_rules") or [],
        "warnings": warnings,
    }


async def _preflight(provider: object) -> None:
    checker = getattr(provider, "require_available", None)
    if callable(checker):
        await checker()


async def _release_models(provider: object, *, keep: str | None = None) -> None:
    unload = getattr(provider, "unload_all_except", None)
    if callable(unload):
        await unload(keep)
        return
    unload = getattr(provider, "unload_models", None)
    if callable(unload):
        await unload()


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
        pages, used_ocr = await _pdf_pages(
            db, exam=exam, data=data, provider=provider, allow_ocr=allow_ocr, kind=kind
        )
    elif not allow_ocr:
        raise ExtractionError(f"{kind} is an image and OCR is unavailable.")
    else:
        text = await _ocr_image(db, exam=exam, image=data, provider=provider, kind=kind)
        pages, used_ocr = [text], True
    return _trim_repeated_lines(pages), used_ocr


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
    started = time.perf_counter()
    result = await transcribe(
        image,
        page_number=1,
        prompt_version="handwriting_v3",
        previous_context=None,
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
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


def _trim_repeated_lines(pages: list[str]) -> list[str]:
    """Remove headers/footers repeated on most pages.

    Only short lines repeated on at least 60% of pages (minimum two) are
    removed. A one-page paper is returned unchanged.
    """
    if len(pages) < 2:
        return pages
    counts: Counter[str] = Counter()
    for page in pages:
        seen = {
            _normalize_for_match(line)
            for line in page.splitlines()
            if _normalize_for_match(line) and len(_normalize_for_match(line)) <= 120
        }
        counts.update(seen)
    threshold = max(2, math.ceil(len(pages) * _HEADER_FOOTER_RATIO))
    repeated = {line for line, count in counts.items() if count >= threshold}
    if not repeated:
        return pages
    trimmed: list[str] = []
    for page in pages:
        kept = [
            line
            for line in page.splitlines()
            if _normalize_for_match(line) not in repeated
        ]
        trimmed.append("\n".join(kept).strip())
    return trimmed


def _normalize_for_match(text: str) -> str:
    """Normalise text for source matching only.

    The original excerpt is preserved as evidence; this function never mutates
    stored text. It handles PDF line wraps, hyphenated line breaks, curly
    quotes/dashes and whitespace differences.
    """
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", text)
    value = value.translate(_MATCH_TRANSLATION)
    # Join words split by a hyphenated line break: "consti-\ntution" -> "constitution".
    value = re.sub(r"-\s*\n\s*", "", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip().casefold()


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text)


def _fuzzy_score(excerpt: str, page_text: str) -> float:
    """Best contiguous token-window similarity between excerpt and page text."""
    excerpt_tokens = _tokens(_normalize_for_match(excerpt))
    page_tokens = _tokens(_normalize_for_match(page_text))
    if not excerpt_tokens or not page_tokens:
        return 0.0
    width = len(excerpt_tokens)
    if len(page_tokens) < width:
        return difflib.SequenceMatcher(
            None, excerpt_tokens, page_tokens, autojunk=False
        ).ratio()

    starts = [
        index
        for index, token in enumerate(page_tokens)
        if token == excerpt_tokens[0]
    ]
    if not starts:
        starts = list(range(0, len(page_tokens) - width + 1))
    best = 0.0
    for start in starts:
        window = page_tokens[start : start + width]
        if len(window) < width:
            continue
        score = difflib.SequenceMatcher(
            None, excerpt_tokens, window, autojunk=False
        ).ratio()
        if score > best:
            best = score
        if best >= 0.999:
            break
    return best


def _match_source(
    source: SourceReference, page_text: dict[tuple[str, int], str]
) -> tuple[str, float]:
    excerpt = (source.excerpt or "").strip()
    text = page_text.get((source.document, source.page), "")
    if not excerpt or not text:
        return "missing", 0.0
    if excerpt in text:
        return "exact", 1.0
    normalized_excerpt = _normalize_for_match(excerpt)
    normalized_text = _normalize_for_match(text)
    if normalized_excerpt and normalized_excerpt in normalized_text:
        return "normalized", 1.0
    score = _fuzzy_score(excerpt, text)
    if score >= _FUZZY_THRESHOLD:
        return "fuzzy", round(score, 3)
    return "missing", round(score, 3)


def validate_raw(
    raw: dict[str, Any],
    *,
    question_paper_pages: list[str],
    answer_key_pages: list[str],
    source_total_marks: float | None = None,
    check_sources: bool = True,
    extraction_mode: str = "single_pass",
    model: str | None = None,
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

        if check_sources:
            match, score = _match_source(question.source, page_text)
            question.source.source_match = match
            question.source.source_match_score = score
            if match == "missing":
                warnings.append(
                    f"{label}: source excerpt was not found on the cited page "
                    f"(best fuzzy match {score:.2f})."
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
            criteria_sum = sum(criterion.max_marks for criterion in question.criteria)
            if abs(criteria_sum - question.max_marks) > 0.01:
                warnings.append(
                    f"{label}: criteria sum {criteria_sum:g} does not equal maximum "
                    f"{question.max_marks:g}; not adjusted."
                )
            for criterion in question.criteria:
                if criterion.max_marks <= 0:
                    warnings.append(
                        f"{label}: criterion '{criterion.description}' has "
                        "non-positive marks."
                    )
                if criterion.source is None:
                    warnings.append(
                        f"{label}: criterion '{criterion.description}' has no source reference."
                    )
                    question.confidence = min(question.confidence, 0.65)
                    continue
                if check_sources:
                    match, score = _match_source(criterion.source, page_text)
                    criterion.source.source_match = match
                    criterion.source.source_match_score = score
                    if match == "missing":
                        warnings.append(
                            f"{label}: criterion '{criterion.description}' source "
                            f"excerpt was not found on the cited page (best fuzzy "
                            f"match {score:.2f})."
                        )
                        question.confidence = min(question.confidence, 0.65)

        if _UNSUPPORTED_RE.search(question.text) and not any(
            "diagram" in warning.lower()
            or "table" in warning.lower()
            or "figure" in warning.lower()
            or "equation" in warning.lower()
            for warning in question.warnings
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
    stated_total = (
        source_total_marks if source_total_marks is not None else draft.exam.total_marks
    )
    if (
        not draft.selection_rules
        and stated_total is not None
        and abs(computed_total - stated_total) > 0.01
    ):
        warnings.append(
            f"Question totals sum to {computed_total:g}, but the source states "
            f"{stated_total:g}."
        )

    if not model:
        warnings.append(
            "Extraction model was not recorded; the draft has incomplete provenance."
        )
    elif "1.5b" in model.lower():
        warnings.append(
            "Rubric extraction used the 1.5B fallback model. Criterion-level "
            "extraction is unreliable at this size; configure "
            "RUBRIC_EXTRACTION_MODEL=qwen3:8b and re-run before applying."
        )

    warnings = list(dict.fromkeys(warnings))
    validation = ExtractionValidation(
        valid=True,
        requires_override=bool(warnings),
        question_count=len(draft.questions),
        computed_total_marks=computed_total,
        extraction_mode=(
            "two_pass" if extraction_mode == "two_pass" else "single_pass"
        ),
        warnings=warnings,
    )
    return draft, validation


def _page_text_map(
    qp_pages: list[str], ak_pages: list[str]
) -> dict[tuple[str, int], str]:
    out: dict[tuple[str, int], str] = {}
    for index, text in enumerate(qp_pages, start=1):
        out[("question_paper", index)] = text
    for index, text in enumerate(ak_pages, start=1):
        out[("answer_key", index)] = text
    return out


def _source_key(source: dict[str, Any]) -> tuple[str, int, str]:
    return (
        str(source.get("document") or ""),
        int(source.get("page") or 0),
        str(source.get("excerpt") or "").strip(),
    )


def _preserve_source_matches(
    validated: RubricDraft, previous: dict[str, Any]
) -> None:
    """Keep match metadata for unchanged sources when re-validating an edit."""
    previous_matches: dict[tuple[str, int, str], tuple[Any, Any]] = {}
    for question in previous.get("questions") or []:
        if not isinstance(question, dict):
            continue
        sources = [question.get("source")]
        sources.extend(
            criterion.get("source")
            for criterion in (question.get("criteria") or [])
            if isinstance(criterion, dict)
        )
        for source in sources:
            if isinstance(source, dict):
                previous_matches[_source_key(source)] = (
                    source.get("source_match"),
                    source.get("source_match_score"),
                )
    for question in validated.questions:
        sources = [question.source]
        sources.extend(
            criterion.source
            for criterion in question.criteria
            if criterion.source is not None
        )
        for source in sources:
            if source.source_match is not None:
                continue
            previous_value = previous_matches.get(_source_key(source.model_dump()))
            if previous_value:
                source.source_match, source.source_match_score = previous_value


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
    return round(
        sum(_clamp(question.confidence) for question in draft.questions)
        / len(draft.questions),
        3,
    )


def _all_warnings(
    draft: RubricDraft, validation: ExtractionValidation
) -> list[str]:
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
    previous = (extraction.parsed_json or {}).get("draft") or {}
    validated, validation = validate_raw(
        draft.model_dump(),
        question_paper_pages=[],
        answer_key_pages=[],
        source_total_marks=None,
        check_sources=False,
        extraction_mode=extraction.extraction_mode or "single_pass",
        model=extraction.model,
    )
    _preserve_source_matches(validated, previous)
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


async def rubric_replacement_preflight(
    db: AsyncSession, *, exam: Exam
) -> RubricReplacementPreflight:
    """Read-only check of whether replacing this exam's rubric is safe.

    A replacement is safe only when no script exists. Scripts with evaluations
    or teacher reviews are never deletable through the test-batch action.
    """
    submissions = list(
        (
            await db.execute(select(Submission).where(Submission.exam_id == exam.id))
        )
        .scalars()
        .all()
    )
    batches = list(
        (
            await db.execute(
                select(ExamBatch)
                .where(ExamBatch.exam_id == exam.id)
                .order_by(ExamBatch.created_at)
            )
        )
        .scalars()
        .all()
    )
    batch_scripts: dict[uuid.UUID, list[BatchScript]] = {}
    all_submission_ids = {submission.id for submission in submissions}
    for batch in batches:
        scripts = list(
            (
                await db.execute(
                    select(BatchScript).where(BatchScript.batch_id == batch.id)
                )
            )
            .scalars()
            .all()
        )
        batch_scripts[batch.id] = scripts
        all_submission_ids.update(script.submission_id for script in scripts)

    evaluations_by_submission: set[uuid.UUID] = set()
    reviews_by_submission: set[uuid.UUID] = set()
    published_submission_ids: set[uuid.UUID] = set()
    if all_submission_ids:
        evaluations_by_submission = set(
            (
                await db.execute(
                    select(Answer.submission_id)
                    .join(Evaluation, Evaluation.answer_id == Answer.id)
                    .where(Answer.submission_id.in_(all_submission_ids))
                    .distinct()
                )
            ).scalars()
        )
        reviews_by_submission = set(
            (
                await db.execute(
                    select(Answer.submission_id)
                    .join(TeacherReview, TeacherReview.answer_id == Answer.id)
                    .where(Answer.submission_id.in_(all_submission_ids))
                    .distinct()
                )
            ).scalars()
        )
        reviews_by_submission |= set(
            (
                await db.execute(
                    select(TeacherSubmission.submission_id).where(
                        TeacherSubmission.submission_id.in_(all_submission_ids)
                    )
                )
            ).scalars()
        )
        published_submission_ids = set(
            (
                await db.execute(
                    select(PublishedResult.submission_id).where(
                        PublishedResult.submission_id.in_(all_submission_ids)
                    )
                )
            ).scalars()
        )

    batch_infos: list[BatchReplacementInfo] = []
    active_batches = 0
    for batch in batches:
        scripts = batch_scripts.get(batch.id, [])
        script_submission_ids = {script.submission_id for script in scripts}
        batch_evaluations = len(script_submission_ids & evaluations_by_submission)
        batch_reviews = len(script_submission_ids & reviews_by_submission)
        batch_publications = len(script_submission_ids & published_submission_ids)
        jobs = list(
            (
                await db.execute(
                    select(ProcessingJob).where(
                        (ProcessingJob.batch_id == batch.id)
                        | (ProcessingJob.submission_id.in_(script_submission_ids))
                    )
                )
            )
            .scalars()
            .all()
        ) if script_submission_ids else []
        active_jobs = any(
            job.status in {JobStatus.PENDING, JobStatus.RUNNING} for job in jobs
        )
        all_jobs_dead = bool(jobs) and all(
            job.status in {JobStatus.FAILED, JobStatus.CANCELLED} for job in jobs
        )
        page_count = sum(max(0, script.page_count or 0) for script in scripts)
        terminal = batch.status in {
            BatchStatus.REVIEW_COMPLETE,
            BatchStatus.RESULTS_READY,
            BatchStatus.PUBLISHED,
        }
        active = (
            bool(scripts)
            and not terminal
            and not (all_jobs_dead and page_count == 0)
        )
        if active:
            active_batches += 1
        can_delete = (
            not batch_evaluations
            and not batch_reviews
            and not batch_publications
            and not active_jobs
            and batch.status != BatchStatus.PUBLISHED
        )
        batch_infos.append(
            BatchReplacementInfo(
                id=batch.id,
                name=batch.name,
                status=batch.status.value,
                scripts_total=len(scripts),
                scripts_with_evaluations=batch_evaluations,
                scripts_with_teacher_reviews=batch_reviews,
                active=active,
                can_delete=can_delete,
            )
        )

    deletable_ids = {
        script.submission_id
        for info in batch_infos
        if info.can_delete
        for script in batch_scripts.get(info.id, [])
    }
    all_scripts_deletable = bool(all_submission_ids) and all_submission_ids <= deletable_ids
    has_evaluations = bool(evaluations_by_submission)
    has_reviews = bool(reviews_by_submission)
    has_publications = bool(published_submission_ids)
    actions = ["apply_to_new_exam"]
    if all_scripts_deletable and not has_evaluations and not has_reviews and not has_publications:
        actions.insert(0, "delete_test_batch")

    blockers: list[ReplacementBlocker] = []
    if all_submission_ids:
        blockers.append(
            ReplacementBlocker(
                code="scripts_attached",
                message=(
                    f"This exam has {len(all_submission_ids)} script(s) attached. "
                    "Replacing the rubric would affect them."
                ),
                actions=actions,
            )
        )
    if has_evaluations:
        blockers.append(
            ReplacementBlocker(
                code="scripts_have_evaluations",
                message=(
                    f"{len(evaluations_by_submission)} script(s) have AI evaluations; "
                    "the rubric cannot be replaced or the batch deleted."
                ),
                actions=["apply_to_new_exam"],
            )
        )
    if has_reviews:
        blockers.append(
            ReplacementBlocker(
                code="scripts_have_teacher_reviews",
                message=(
                    f"{len(reviews_by_submission)} script(s) have teacher reviews; "
                    "the rubric cannot be replaced or the batch deleted."
                ),
                actions=["apply_to_new_exam"],
            )
        )
    if has_publications:
        blockers.append(
            ReplacementBlocker(
                code="scripts_have_publications",
                message="Published results depend on this rubric; use Apply to a new exam.",
                actions=["apply_to_new_exam"],
            )
        )
    if active_batches and not all_submission_ids:
        blockers.append(
            ReplacementBlocker(
                code="active_batches",
                message=f"{active_batches} batch(es) are still active.",
                actions=["go_to_batches", "apply_to_new_exam"],
            )
        )
    if exam.rubric_status != RubricStatus.DRAFT:
        blockers.append(
            ReplacementBlocker(
                code="rubric_locked",
                message=(
                    "The rubric is locked. Create a new rubric version or apply "
                    "the draft to a new exam."
                ),
                actions=["apply_to_new_exam"],
            )
        )

    return RubricReplacementPreflight(
        can_replace=(
            not all_submission_ids
            and active_batches == 0
            and exam.rubric_status == RubricStatus.DRAFT
        ),
        scripts_total=len(all_submission_ids),
        scripts_with_evaluations=len(evaluations_by_submission),
        scripts_with_teacher_reviews=len(reviews_by_submission),
        active_batches=active_batches,
        blockers=blockers,
        batches=batch_infos,
    )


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
        raise ExtractionError(
            "Cannot replace the rubric while scripts are attached to this exam."
        )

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

    total = await _write_draft_to_exam(db, exam=exam, draft=draft)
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
            "model": extraction.model,
            "prompt_version": extraction.prompt_version,
            "extraction_mode": extraction.extraction_mode,
        },
        institution_id=exam.institution_id,
    )
    return validation


async def _write_draft_to_exam(
    db: AsyncSession, *, exam: Exam, draft: RubricDraft
) -> Decimal:
    """Write a validated draft into an exam's live rubric rows.

    The caller decides whether the rubric must stay unlocked; this helper only
    materialises questions and criteria and recomputes the total.
    """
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
    await db.flush()
    return total


async def apply_to_new_exam(
    db: AsyncSession, *, extraction: RubricExtraction, actor: User
) -> Exam:
    """Create a clean draft exam from a staged rubric draft.

    The clone links the source papers read-only and copies no scripts, batches,
    OCR rows, evaluations or reviews. The original exam is untouched.
    """
    if extraction.status != RubricExtractionStatus.DRAFT_READY:
        raise ExtractionError("Only a ready draft can be applied.")
    source = await db.get(Exam, extraction.exam_id)
    if source is None:
        raise ExtractionError("Examination not found.")
    validation = ExtractionValidation.model_validate(
        (extraction.parsed_json or {}).get("validation") or {}
    )
    if not validation.valid:
        raise ExtractionError("The draft has fatal validation errors and cannot be applied.")
    draft = RubricDraft.model_validate((extraction.parsed_json or {}).get("draft") or {})
    if not draft.questions:
        raise ExtractionError("The draft contains no questions.")

    new_exam = Exam(
        owner_id=source.owner_id,
        institution_id=source.institution_id,
        title=f"{source.title} (rubric revision)"[:250],
        subject=source.subject,
        subject_code=source.subject_code,
        course=source.course,
        academic_year=source.academic_year,
        semester=source.semester,
        exam_date=source.exam_date,
        duration_minutes=source.duration_minutes,
        instructions=source.instructions,
        status=ExamStatus.DRAFT,
        rubric_status=RubricStatus.DRAFT,
        rubric_version=0,
        question_paper_storage_key=source.question_paper_storage_key,
        question_paper_filename=source.question_paper_filename,
        answer_key_storage_key=source.answer_key_storage_key,
        answer_key_filename=source.answer_key_filename,
        processing_policy=source.processing_policy,
        ai_enabled=source.ai_enabled,
        blind_first_default=source.blind_first_default,
    )
    db.add(new_exam)
    await db.flush()
    total = await _write_draft_to_exam(db, exam=new_exam, draft=draft)
    await db.flush()
    await audit_service.record(
        db,
        action="exam.rubric.applied_to_new_exam",
        entity_type="exam",
        actor=actor,
        entity_id=new_exam.id,
        description=(
            f"Created '{new_exam.title}' from extraction {extraction.id}: "
            f"{len(draft.questions)} question(s), {total:g} marks, no scripts copied."
        ),
        old_value={"source_exam_id": str(source.id)},
        new_value={
            "extraction_id": str(extraction.id),
            "source_exam_id": str(source.id),
            "questions": len(draft.questions),
            "total_marks": float(total),
            "question_paper_linked": bool(source.question_paper_storage_key),
            "answer_key_linked": bool(source.answer_key_storage_key),
            "scripts_copied": 0,
            "rubric_status": "draft",
        },
        institution_id=source.institution_id,
    )
    return new_exam


def _question_type(value: str) -> QuestionType:
    try:
        return QuestionType(value)
    except ValueError:
        return QuestionType.OTHER
