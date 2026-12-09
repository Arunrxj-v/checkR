"""Deterministic rubric-extraction tests.

The real provider is never called. A fake provider returns scripted drafts so
the staging, validation, review and apply paths are reproducible.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select

from app.ai.types import OCRPageResult
from app.db.enums import RubricExtractionStatus, UserRole
from app.models.exam import Exam, MarkingCriterion, Question
from app.services import rubric_extraction_service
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
