"""Deterministic rubric-extraction tests.

The real provider is never called. A fake provider returns scripted drafts so
the staging, validation, review and apply paths are reproducible.
"""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
from sqlalchemy import select

from app.ai.base import AIProviderError
from app.ai.factory import get_extraction_provider, shutdown_extraction_provider
from app.ai.ollama import OllamaProvider
from app.ai.types import OCRPageResult
from app.core.config import settings
from app.db.enums import RubricExtractionStatus, UserRole
from app.models.audit import AuditLog
from app.models.exam import Exam, MarkingCriterion, Question
from app.schemas.extraction import SourceReference
from app.services import rubric_extraction_service
from app.services.rubric_extraction_service import (
    _match_source,
    _trim_repeated_lines,
    validate_raw,
)
from tests.conftest import pdf_bytes
from tests.test_university_flow import _login, _provision, _team

QP_TEXT = [
    "Q1. Explain alpha. [5]",
    "Q2. Explain beta. [4]",
    "Q3. Explain gamma. [3]",
]
AK_TEXT = [
    "Q1. Alpha expected answer.",
    "Q2. Beta expected answer.",
    "Q3. Gamma expected answer.",
]


def _source(document: str, excerpt: str, page: int = 1) -> dict:
    return {"document": document, "page": page, "excerpt": excerpt}


def _criterion(description: str, marks: float, excerpt: str) -> dict:
    return {
        "description": description,
        "max_marks": marks,
        "source": _source("answer_key", excerpt),
    }


def _three_question_draft() -> dict:
    return {
        "exam": {"title": "Constitution test", "subject": "Constitution", "total_marks": 12},
        "questions": [
            {
                "number": "1",
                "text": "Explain alpha.",
                "max_marks": 5,
                "question_type": "explanation",
                "expected_answer": "Alpha expected answer.",
                "keywords": ["alpha"],
                "criteria": [
                    _criterion("Alpha concept", 3, "Q1. Alpha expected answer."),
                    _criterion("Alpha detail", 2, "Q1. Alpha expected answer."),
                ],
                "selection_group": None,
                "source": _source("question_paper", "Q1. Explain alpha. [5]"),
                "confidence": 0.9,
                "warnings": [],
            },
            {
                "number": "2",
                "text": "Explain beta.",
                "max_marks": 4,
                "question_type": "explanation",
                "expected_answer": "Beta expected answer.",
                "keywords": ["beta"],
                "criteria": [
                    _criterion("Beta concept", 2, "Q2. Beta expected answer."),
                    _criterion("Beta detail", 2, "Q2. Beta expected answer."),
                ],
                "selection_group": None,
                "source": _source("question_paper", "Q2. Explain beta. [4]"),
                "confidence": 0.85,
                "warnings": [],
            },
            {
                "number": "3",
                "text": "Explain gamma.",
                "max_marks": 3,
                "question_type": "explanation",
                "expected_answer": "Gamma expected answer.",
                "keywords": ["gamma"],
                "criteria": [
                    _criterion("Gamma concept", 1.5, "Q3. Gamma expected answer."),
                    _criterion("Gamma detail", 1.5, "Q3. Gamma expected answer."),
                ],
                "selection_group": None,
                "source": _source("question_paper", "Q3. Explain gamma. [3]"),
                "confidence": 0.8,
                "warnings": [],
            },
        ],
        "selection_rules": [],
        "warnings": [],
    }


class FakeProvider:
    name = "fake"
    model = "fake-model"
    is_mock = False

    def __init__(self, result: dict | None = None, scanned_text: str | None = None):
        self.result = result if result is not None else _three_question_draft()
        self.scanned_text = scanned_text
        self.ocr_calls = 0

    async def require_available(self):
        return None

    async def transcribe_page(
        self, image_bytes, *, page_number, prompt_version="", previous_context=None
    ):
        self.ocr_calls += 1
        return OCRPageResult(
            text=self.scanned_text or "\n".join(QP_TEXT),
            confidence=0.9,
            regions=[],
            raw={},
            provider=self.name,
            model=self.model,
            prompt_version=prompt_version,
            is_mock=False,
        )

    async def extract_rubric(self, *, system, user, images=None):
        return self.result


async def _exam_with_papers(client, db, *, suffix: str, qp_pdf: bytes | None = None):
    team = await _team(client, db, suffix=suffix)
    resp = await client.post(
        "/api/exams",
        json={
            "title": "Constitution test",
            "subject": "Constitution",
            "status": "draft",
        },
        headers=team["cell_headers"],
    )
    assert resp.status_code == 201, resp.text
    exam = resp.json()
    for kind, data in (
        ("question_paper", qp_pdf or pdf_bytes(["\n".join(QP_TEXT)])),
        ("answer_key", pdf_bytes(["\n".join(AK_TEXT)])),
    ):
        uploaded = await client.post(
            f"/api/exams/{exam['id']}/papers?kind={kind}",
            files={"file": (f"{kind}.pdf", data, "application/pdf")},
            headers=team["cell_headers"],
        )
        assert uploaded.status_code == 201, uploaded.text
    return team, exam


async def _start_and_process(client, db, team, exam, provider):
    started = await client.post(
        f"/api/exams/{exam['id']}/extractions", headers=team["cell_headers"]
    )
    assert started.status_code == 202, started.text
    extraction_id = uuid.UUID(started.json()["id"])
    result = await rubric_extraction_service.process_extraction(
        db, extraction_id, provider=provider
    )
    await db.commit()
    return extraction_id, result


async def test_text_paper_extracts_three_questions_and_applies(client, db):
    team, exam = await _exam_with_papers(client, db, suffix="ext-a")
    extraction_id, result = await _start_and_process(
        client, db, team, exam, FakeProvider()
    )
    assert result.status == RubricExtractionStatus.DRAFT_READY
    detail = await client.get(
        f"/api/exams/{exam['id']}/extractions/{extraction_id}",
        headers=team["cell_headers"],
    )
    body = detail.json()
    assert body["status"] == "draft_ready"
    assert len(body["draft"]["questions"]) == 3
    assert body["draft"]["questions"][0]["max_marks"] == 5

    applied = await client.post(
        f"/api/exams/{exam['id']}/extractions/{extraction_id}/apply",
        json={"accept_warnings": False, "replace_existing": False},
        headers=team["cell_headers"],
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["status"] == "applied"

    db.expire_all()
    row = await db.get(Exam, uuid.UUID(exam["id"]))
    assert row is not None
    assert row.rubric_status.value == "draft"  # never auto-locked
    assert float(row.total_marks) == 12
    questions = (
        await db.execute(select(Question).where(Question.exam_id == row.id))
    ).scalars().all()
    assert len(questions) == 3
    assert questions[0].source_reference["document"] == "question_paper"
    criteria = (
        await db.execute(
            select(MarkingCriterion).where(MarkingCriterion.question_id == questions[0].id)
        )
    ).scalars().all()
    assert len(criteria) == 2
    assert criteria[0].source_reference["document"] == "answer_key"


async def test_scanned_question_paper_uses_vision_provider(client, db):
    blank = pdf_bytes([""])
    team, exam = await _exam_with_papers(client, db, suffix="ext-b", qp_pdf=blank)
    provider = FakeProvider()
    extraction_id, result = await _start_and_process(client, db, team, exam, provider)
    assert result.status == RubricExtractionStatus.DRAFT_READY
    assert provider.ocr_calls >= 1
    detail = await client.get(
        f"/api/exams/{exam['id']}/extractions/{extraction_id}",
        headers=team["cell_headers"],
    )
    assert len(detail.json()["draft"]["questions"]) == 3


async def test_malformed_json_fails_without_writing_questions(client, db):
    team, exam = await _exam_with_papers(client, db, suffix="ext-c")
    extraction_id, result = await _start_and_process(
        client, db, team, exam, FakeProvider({"questions": []})
    )
    assert result.status == RubricExtractionStatus.FAILED
    detail = await client.get(
        f"/api/exams/{exam['id']}/extractions/{extraction_id}",
        headers=team["cell_headers"],
    )
    assert detail.json()["status"] == "failed"
    questions = (
        await db.execute(select(Question).where(Question.exam_id == uuid.UUID(exam["id"])))
    ).scalars().all()
    assert questions == []


async def test_criteria_sum_mismatch_requires_explicit_override(client, db):
    draft = _three_question_draft()
    draft["questions"][0]["criteria"] = [
        _criterion("Only part", 3, "Q1. Alpha expected answer.")
    ]
    team, exam = await _exam_with_papers(client, db, suffix="ext-d")
    extraction_id, result = await _start_and_process(
        client, db, team, exam, FakeProvider(draft)
    )
    assert result.status == RubricExtractionStatus.DRAFT_READY
    body = (
        await client.get(
            f"/api/exams/{exam['id']}/extractions/{extraction_id}",
            headers=team["cell_headers"],
        )
    ).json()
    assert any("criteria sum" in warning for warning in body["warnings"])
    refused = await client.post(
        f"/api/exams/{exam['id']}/extractions/{extraction_id}/apply",
        json={"accept_warnings": False, "replace_existing": False},
        headers=team["cell_headers"],
    )
    assert refused.status_code == 409
    applied = await client.post(
        f"/api/exams/{exam['id']}/extractions/{extraction_id}/apply",
        json={"accept_warnings": True, "replace_existing": False},
        headers=team["cell_headers"],
    )
    assert applied.status_code == 200, applied.text


async def test_choice_rules_are_stored_and_flagged(client, db):
    draft = _three_question_draft()
    draft["selection_rules"] = [{"group": "A", "choose": 2, "of": 3, "marks": 12}]
    team, exam = await _exam_with_papers(client, db, suffix="ext-e")
    extraction_id, result = await _start_and_process(
        client, db, team, exam, FakeProvider(draft)
    )
    assert result.status == RubricExtractionStatus.DRAFT_READY
    body = (
        await client.get(
            f"/api/exams/{exam['id']}/extractions/{extraction_id}",
            headers=team["cell_headers"],
        )
    ).json()
    assert body["draft"]["selection_rules"][0]["choose"] == 2
    assert any("Choice rules" in warning for warning in body["warnings"])
    refused = await client.post(
        f"/api/exams/{exam['id']}/extractions/{extraction_id}/apply",
        json={"accept_warnings": False, "replace_existing": False},
        headers=team["cell_headers"],
    )
    assert refused.status_code == 409


async def test_unsupported_diagram_is_warned_not_invented(client, db):
    draft = _three_question_draft()
    draft["questions"][0]["text"] = "Draw a diagram of the constitutional structure."
    team, exam = await _exam_with_papers(client, db, suffix="ext-f")
    extraction_id, result = await _start_and_process(
        client, db, team, exam, FakeProvider(draft)
    )
    body = (
        await client.get(
            f"/api/exams/{exam['id']}/extractions/{extraction_id}",
            headers=team["cell_headers"],
        )
    ).json()
    assert any("diagram" in warning.lower() for warning in body["warnings"])


async def test_rerun_creates_new_draft_and_keeps_history(client, db):
    team, exam = await _exam_with_papers(client, db, suffix="ext-g")
    first_id, first = await _start_and_process(client, db, team, exam, FakeProvider())
    second_id, second = await _start_and_process(client, db, team, exam, FakeProvider())
    assert first_id != second_id
    assert first.status == RubricExtractionStatus.DRAFT_READY
    assert second.status == RubricExtractionStatus.DRAFT_READY
    history = await client.get(
        f"/api/exams/{exam['id']}/extractions", headers=team["cell_headers"]
    )
    assert history.status_code == 200
    assert len(history.json()) == 2


async def test_permissions_block_teacher_uploader_student(client, db):
    team, exam = await _exam_with_papers(client, db, suffix="ext-h")
    student = await _provision(
        db,
        institution=team["institution"],
        role=UserRole.STUDENT,
        email="ext-student@test.edu",
    )
    student_headers = await _login(client, student.email)
    for headers in (
        team["teacher_headers"],
        team["uploader_headers"],
        student_headers,
    ):
        resp = await client.post(
            f"/api/exams/{exam['id']}/extractions", headers=headers
        )
        assert resp.status_code in (403, 404), resp.text


async def test_invalid_question_number_apply_is_transactional(client, db):
    draft = _three_question_draft()
    draft["questions"][0]["number"] = "not-a-number"
    team, exam = await _exam_with_papers(client, db, suffix="ext-i")
    extraction_id, _ = await _start_and_process(
        client, db, team, exam, FakeProvider(draft)
    )
    applied = await client.post(
        f"/api/exams/{exam['id']}/extractions/{extraction_id}/apply",
        json={"accept_warnings": True, "replace_existing": False},
        headers=team["cell_headers"],
    )
    assert applied.status_code == 409
    db.expire_all()
    questions = (
        await db.execute(select(Question).where(Question.exam_id == uuid.UUID(exam["id"])))
    ).scalars().all()
    assert questions == []


async def test_source_excerpt_mismatch_is_flagged(client, db):
    draft = _three_question_draft()
    draft["questions"][0]["source"]["excerpt"] = "This is not in the question paper."
    team, exam = await _exam_with_papers(client, db, suffix="ext-j")
    extraction_id, _ = await _start_and_process(
        client, db, team, exam, FakeProvider(draft)
    )
    body = (
        await client.get(
            f"/api/exams/{exam['id']}/extractions/{extraction_id}",
            headers=team["cell_headers"],
        )
    ).json()
    assert any("source excerpt" in warning for warning in body["warnings"])


async def test_extraction_provider_uses_dedicated_model(monkeypatch):
    monkeypatch.setattr(settings, "rubric_extraction_provider", "ollama")
    monkeypatch.setattr(settings, "rubric_extraction_model", "qwen3:8b")
    monkeypatch.setattr(settings, "ollama_evaluation_model", "qwen2.5:1.5b")
    shutdown_extraction_provider()
    try:
        provider = get_extraction_provider()
        assert provider.evaluation_model == "qwen3:8b"
        assert provider.evaluation_model != settings.evaluation_model
    finally:
        shutdown_extraction_provider()


def test_empty_extraction_model_falls_back_with_warning(monkeypatch):
    monkeypatch.setattr(settings, "rubric_extraction_model", "")
    monkeypatch.setattr(settings, "ollama_evaluation_model", "qwen2.5:1.5b")
    assert settings.rubric_extraction_model_effective == "qwen2.5:1.5b"
    assert any("RUBRIC_EXTRACTION_MODEL" in warning for warning in settings.warnings())


async def test_five_criteria_for_five_mark_question(client, db):
    draft = _three_question_draft()
    draft["questions"][0]["criteria"] = [
        _criterion(f"Point {index}", 1, "Q1. Alpha expected answer.")
        for index in range(1, 6)
    ]
    team, exam = await _exam_with_papers(client, db, suffix="ext-k")
    extraction_id, result = await _start_and_process(
        client, db, team, exam, FakeProvider(draft)
    )
    body = (
        await client.get(
            f"/api/exams/{exam['id']}/extractions/{extraction_id}",
            headers=team["cell_headers"],
        )
    ).json()
    question = body["draft"]["questions"][0]
    assert result.status == RubricExtractionStatus.DRAFT_READY
    assert len(question["criteria"]) == 5
    assert sum(item["max_marks"] for item in question["criteria"]) == 5
    assert question["source"]["source_match"] == "exact"
    assert all(item["source"]["source_match"] == "exact" for item in question["criteria"])
    assert not any("criteria sum" in warning for warning in body["warnings"])


async def test_total_only_answer_key_yields_one_criterion_and_warning(client, db):
    draft = _three_question_draft()
    draft["questions"][0]["criteria"] = [
        _criterion("Whole question", 5, "Q1. Alpha expected answer.")
    ]
    team, exam = await _exam_with_papers(client, db, suffix="ext-l")
    extraction_id, _ = await _start_and_process(
        client, db, team, exam, FakeProvider(draft)
    )
    body = (
        await client.get(
            f"/api/exams/{exam['id']}/extractions/{extraction_id}",
            headers=team["cell_headers"],
        )
    ).json()
    question = body["draft"]["questions"][0]
    assert len(question["criteria"]) == 1
    assert question["criteria"][0]["max_marks"] == 5
    assert any(
        "only a whole-question criterion" in warning for warning in body["warnings"]
    )


def test_source_normalization_handles_line_wraps_and_hyphenation():
    page = "Explain the consti-\ntution and the three types of\nemergency."
    source = SourceReference(
        document="question_paper",
        page=1,
        excerpt="Explain the constitution and the three types of emergency.",
    )
    match, score = _match_source(source, {("question_paper", 1): page})
    assert match == "normalized"
    assert score == 1.0


def test_source_normalization_handles_curly_quotes_and_dashes():
    page = "The \u201cbasic structure\u201d doctrine \u2014 explained."
    source = SourceReference(
        document="question_paper",
        page=1,
        excerpt='The "basic structure" doctrine - explained.',
    )
    match, score = _match_source(source, {("question_paper", 1): page})
    assert match == "normalized"
    assert score == 1.0


def test_repeated_page_headers_are_trimmed():
    pages = [
        "UNIVERSITY OF CHECKR\nQuestion one",
        "UNIVERSITY OF CHECKR\nQuestion two",
        "UNIVERSITY OF CHECKR\nQuestion three",
    ]
    trimmed = _trim_repeated_lines(pages)
    assert all("UNIVERSITY OF CHECKR" not in page for page in trimmed)
    assert all("Question" in page for page in trimmed)


def test_normalized_match_does_not_warn():
    draft = _three_question_draft()
    draft["questions"][0]["source"]["excerpt"] = "Q1. Explain\nalpha. [5]"
    validated, validation = validate_raw(
        draft,
        question_paper_pages=["\n".join(QP_TEXT)],
        answer_key_pages=["\n".join(AK_TEXT)],
        model="qwen3:8b",
    )
    assert validated.questions[0].source.source_match == "normalized"
    assert not any("source excerpt" in warning for warning in validation.warnings)


def test_missing_source_still_warns_and_lowers_confidence():
    draft = _three_question_draft()
    draft["questions"][0]["source"]["excerpt"] = "This is not in the question paper."
    validated, validation = validate_raw(
        draft,
        question_paper_pages=["\n".join(QP_TEXT)],
        answer_key_pages=["\n".join(AK_TEXT)],
        model="qwen3:8b",
    )
    assert validated.questions[0].source.source_match == "missing"
    assert validated.questions[0].confidence <= 0.55
    assert any("source excerpt" in warning for warning in validation.warnings)


class TwoPassProvider(FakeProvider):
    def __init__(self):
        super().__init__()
        self.systems: list[str] = []

    async def extract_rubric(self, *, system, user, images=None):
        self.systems.append(system)
        if "PASS 1" in system:
            return {
                "exam": {
                    "title": "Constitution test",
                    "subject": "Constitution",
                    "total_marks": 5,
                },
                "questions": [
                    {
                        "number": "1",
                        "text": "Explain alpha.",
                        "max_marks": 5,
                        "question_type": "explanation",
                        "expected_answer": None,
                        "keywords": [],
                        "criteria": [],
                        "selection_group": None,
                        "source": _source("question_paper", "Q1. Explain alpha. [5]"),
                        "confidence": 0.9,
                        "warnings": [],
                    }
                ],
                "selection_rules": [],
                "warnings": [],
            }
        return {
            "questions": [
                {
                    "number": "1",
                    "expected_answer": "Alpha expected answer.",
                    "keywords": ["alpha"],
                    "criteria": [
                        _criterion(f"Point {index}", 1, "Q1. Alpha expected answer.")
                        for index in range(1, 6)
                    ],
                    "source": _source("answer_key", "Q1. Alpha expected answer."),
                    "confidence": 0.9,
                    "warnings": [],
                }
            ],
            "warnings": [],
        }


async def test_long_paper_uses_two_pass_mode(client, db, monkeypatch):
    monkeypatch.setattr(settings, "rubric_extraction_num_ctx", 30)
    long_qp = pdf_bytes(
        ["Q1. Explain alpha. [5]\n" + ("Background material. " * 100)]
    )
    team, exam = await _exam_with_papers(
        client, db, suffix="ext-m", qp_pdf=long_qp
    )
    provider = TwoPassProvider()
    extraction_id, result = await _start_and_process(
        client, db, team, exam, provider
    )
    body = (
        await client.get(
            f"/api/exams/{exam['id']}/extractions/{extraction_id}",
            headers=team["cell_headers"],
        )
    ).json()
    assert result.status == RubricExtractionStatus.DRAFT_READY
    assert result.extraction_mode == "two_pass"
    assert body["extraction_mode"] == "two_pass"
    assert body["validation"]["extraction_mode"] == "two_pass"
    assert len(body["draft"]["questions"]) == 1
    assert len(body["draft"]["questions"][0]["criteria"]) == 5
    assert sum(
        item["max_marks"] for item in body["draft"]["questions"][0]["criteria"]
    ) == 5
    assert len(provider.systems) == 2
    assert any("PASS 1" in system for system in provider.systems)


class MissingModelProvider(FakeProvider):
    async def extract_rubric(self, *, system, user, images=None):
        raise AIProviderError(
            "qwen3:8b is not installed. Run: ollama pull qwen3:8b",
            retryable=False,
            kind="model_missing",
        )


async def test_unavailable_extraction_model_fails_without_questions(client, db):
    team, exam = await _exam_with_papers(client, db, suffix="ext-n")
    extraction_id, result = await _start_and_process(
        client, db, team, exam, MissingModelProvider()
    )
    assert result.status == RubricExtractionStatus.FAILED
    assert "qwen3:8b" in (result.error or "")
    questions = (
        await db.execute(select(Question).where(Question.exam_id == uuid.UUID(exam["id"])))
    ).scalars().all()
    assert questions == []


async def test_oom_is_not_retried():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(500, text="out of memory")

    provider = OllamaProvider(
        base_url="http://test",
        evaluation_model="qwen3:8b",
        transport=httpx.MockTransport(handler),
        max_retries=2,
    )
    try:
        with pytest.raises(AIProviderError) as exc:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert calls == 1
    assert exc.value.kind == "oom"
    assert "unload other models" in str(exc.value).lower()


async def test_draft_ready_audit_event_is_recorded(client, db):
    team, exam = await _exam_with_papers(client, db, suffix="ext-o")
    await _start_and_process(client, db, team, exam, FakeProvider())
    events = (
        await db.execute(
            select(AuditLog).where(AuditLog.action == "exam.rubric.draft_ready")
        )
    ).scalars().all()
    assert events


def test_fuzzy_token_match_is_accepted_without_warning():
    page = (
        "Explain the three types of emergencies provided for in the "
        "Constitution of India."
    )
    source = SourceReference(
        document="question_paper",
        page=1,
        excerpt=(
            "Explain the three types of emergency provided for in the "
            "Constitution of India."
        ),
    )
    match, score = _match_source(source, {("question_paper", 1): page})
    assert match == "fuzzy"
    assert 0.92 <= score <= 1.0


async def test_apply_is_forbidden_for_teacher_uploader_student(client, db):
    team, exam = await _exam_with_papers(client, db, suffix="ext-p")
    started = await client.post(
        f"/api/exams/{exam['id']}/extractions", headers=team["cell_headers"]
    )
    assert started.status_code == 202, started.text
    extraction_id = started.json()["id"]
    student = await _provision(
        db,
        institution=team["institution"],
        role=UserRole.STUDENT,
        email="ext-student-apply@test.edu",
    )
    student_headers = await _login(client, student.email)
    for headers in (
        team["teacher_headers"],
        team["uploader_headers"],
        student_headers,
    ):
        resp = await client.post(
            f"/api/exams/{exam['id']}/extractions/{extraction_id}/apply",
            json={"accept_warnings": True, "replace_existing": False},
            headers=headers,
        )
        assert resp.status_code in (403, 404), resp.text


def test_answer_key_mark_bullets_become_separate_criteria():
    draft = {
        "exam": {"title": "TCP", "subject": "Networks", "total_marks": 5},
        "questions": [
            {
                "number": "1",
                "text": "Explain the TCP three-way handshake.",
                "max_marks": 5,
                "question_type": "explanation",
                "expected_answer": "SYN, SYN-ACK and ACK in the correct order.",
                "keywords": ["SYN", "SYN-ACK", "ACK"],
                "criteria": [
                    {
                        "description": "SYN segment",
                        "max_marks": 1,
                        "source": _source("answer_key", "SYN 1"),
                    },
                    {
                        "description": "SYN-ACK segment",
                        "max_marks": 1,
                        "source": _source("answer_key", "SYN-ACK 1"),
                    },
                    {
                        "description": "ACK segment",
                        "max_marks": 1,
                        "source": _source("answer_key", "ACK 1"),
                    },
                    {
                        "description": "Correct order",
                        "max_marks": 1,
                        "source": _source("answer_key", "correct order 1"),
                    },
                    {
                        "description": "Purpose of the handshake",
                        "max_marks": 1,
                        "source": _source("answer_key", "purpose 1"),
                    },
                ],
                "selection_group": None,
                "source": _source(
                    "question_paper", "Explain the TCP three-way handshake. [5]"
                ),
                "confidence": 0.95,
                "warnings": [],
            }
        ],
        "selection_rules": [],
        "warnings": [],
    }
    validated, validation = validate_raw(
        draft,
        question_paper_pages=["Explain the TCP three-way handshake. [5]"],
        answer_key_pages=[
            "Question 1: TCP handshake.\nSYN 1\nSYN-ACK 1\nACK 1\n"
            "correct order 1\npurpose 1"
        ],
        model="qwen3:8b",
    )
    criteria = validated.questions[0].criteria
    assert len(criteria) == 5
    assert sum(criterion.max_marks for criterion in criteria) == 5
    assert all(criterion.source.source_match == "exact" for criterion in criteria)
    assert not any("criteria sum" in warning for warning in validation.warnings)


async def test_ollama_extraction_passes_explicit_qwen_options(monkeypatch):
    captured: dict = {}

    def handler(request):
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "qwen3:8b",
                "done": True,
                "message": {"role": "assistant", "content": '{"ok": true}'},
            },
        )

    provider = OllamaProvider(
        base_url="http://test",
        evaluation_model="qwen3:8b",
        transport=httpx.MockTransport(handler),
        max_retries=0,
    )
    monkeypatch.setattr(settings, "rubric_extraction_num_ctx", 16384)
    monkeypatch.setattr(settings, "rubric_extraction_num_predict", 8192)
    monkeypatch.setattr(settings, "rubric_extraction_temperature", 0.0)
    monkeypatch.setattr(settings, "rubric_extraction_think", False)
    monkeypatch.setattr(settings, "rubric_extraction_keep_alive", "0")
    try:
        await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()

    assert captured["model"] == "qwen3:8b"
    assert captured["think"] is False
    assert captured["keep_alive"] == 0
    assert captured["options"]["num_ctx"] == 16384
    assert captured["options"]["num_predict"] == 8192
    assert captured["options"]["temperature"] == 0.0
