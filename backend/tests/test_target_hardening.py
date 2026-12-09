"""Hardening acceptance tests: exceptions, budgets, evidence, lock rules."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.ai.base import AIProviderError
from app.ai.factory import build_provider
from app.ai.types import AnswerEvaluationResult, CriterionOutcome
from app.ai.validation import validate_evaluation
from app.core.config import settings
from app.db.enums import ExamStatus, ProcessingPolicy, ScriptStatus, UserRole
from app.models.batch import BatchScript, ExceptionRecord
from app.models.usage import ProviderUsage
from app.services import batch_service, cost_service
from tests.conftest import create_exam_with_questions
from tests.test_university_flow import (
    _assign,
    _batch_with_two_scripts,
    _locked_exam,
    _process_batch,
    _team,
)


async def test_batch_exception_isolation_retry_and_resolution(client, db):
    team = await _team(client, db, suffix="e")
    exam = await _locked_exam(client, team["cell_headers"])
    await _assign(
        client,
        exam_id=exam["id"],
        headers=team["cell_headers"],
        user_id=team["uploader"].id,
        role="uploader",
    )
    await _assign(
        client,
        exam_id=exam["id"],
        headers=team["cell_headers"],
        user_id=team["teacher"].id,
        role="teacher",
    )
    batch_id = await _batch_with_two_scripts(
        client,
        exam=exam,
        uploader_headers=team["uploader_headers"],
        teacher_headers=team["teacher_headers"],
    )

    scripts = (
        await db.execute(
            select(BatchScript)
            .where(BatchScript.batch_id == uuid.UUID(batch_id))
            .order_by(BatchScript.sort_order)
        )
    ).scalars().all()
    assert len(scripts) == 2

    # Simulate one permanent worker failure; the other script still completes.
    await batch_service.mark_script_exception(
        db,
        submission_id=scripts[0].submission_id,
        stage="ocr",
        code="unreadable_page",
        message="The page could not be read.",
    )
    await db.commit()
    await _process_batch(db, batch_id)

    batch = await batch_service.get_batch(db, uuid.UUID(batch_id))
    await db.refresh(batch)
    assert batch.status.value == "ready_for_review"
    assert scripts[0].status == ScriptStatus.EXCEPTION
    assert scripts[1].status == ScriptStatus.READY_FOR_REVIEW

    exceptions = (
        await db.execute(
            select(ExceptionRecord).where(ExceptionRecord.batch_id == batch.id)
        )
    ).scalars().all()
    assert len(exceptions) == 1
    assert exceptions[0].status.value == "open"

    # Retry only works for an exception; a second retry is refused.
    retry = await client.post(
        f"/api/batches/{batch_id}/scripts/{scripts[0].id}/retry",
        headers=team["uploader_headers"],
    )
    assert retry.status_code == 200, retry.text
    second = await client.post(
        f"/api/batches/{batch_id}/scripts/{scripts[0].id}/retry",
        headers=team["uploader_headers"],
    )
    assert second.status_code == 400, second.text

    # Resolve the exception with a reason (audited).
    resolve = await client.post(
        f"/api/batches/{batch_id}/exceptions/{exceptions[0].id}/resolve",
        json={"resolution_note": "Uploader confirmed the page was blank."},
        headers=team["uploader_headers"],
    )
    assert resolve.status_code == 200, resolve.text
    assert resolve.json()["status"] == "resolved"


async def test_rubric_lock_validation(client, db):
    team = await _team(client, db, suffix="f")

    # An active exam without questions is rejected at creation.
    empty = await client.post(
        "/api/exams",
        json={"title": "Empty", "subject": "None", "status": "active"},
        headers=team["cell_headers"],
    )
    assert empty.status_code == 400, empty.text

    exam = await create_exam_with_questions(client, team["cell_headers"])
    # Break the criteria sum; locking must refuse.
    question = exam["questions"][0]
    edit = await client.patch(
        f"/api/questions/{question['id']}",
        json={"criteria": [{"name": "Only one", "max_marks": 1}]},
        headers=team["cell_headers"],
    )
    assert edit.status_code == 200, edit.text
    lock = await client.post(
        f"/api/exams/{exam['id']}/rubric/lock", headers=team["cell_headers"]
    )
    assert lock.status_code == 400, lock.text
    assert "does not equal" in lock.json()["detail"].lower()


async def test_publication_refused_before_teacher_review(client, db):
    team = await _team(client, db, suffix="g")
    exam = await _locked_exam(client, team["cell_headers"])
    await _assign(
        client,
        exam_id=exam["id"],
        headers=team["cell_headers"],
        user_id=team["uploader"].id,
        role="uploader",
    )
    batch_id = await _batch_with_two_scripts(
        client,
        exam=exam,
        uploader_headers=team["uploader_headers"],
        teacher_headers=team["teacher_headers"],
    )
    await _process_batch(db, batch_id)
    publish = await client.post(
        f"/api/exams/{exam['id']}/publish",
        json={},
        headers=team["cell_headers"],
    )
    assert publish.status_code == 409, publish.text
    assert "teacher decision" in publish.json()["detail"].lower() or "review" in publish.json()["detail"].lower()


def test_evidence_must_be_an_exact_substring_of_the_transcript():
    result = AnswerEvaluationResult(
        awarded_marks=2,
        max_marks=2,
        confidence=0.9,
        reasoning="The answer matches.",
        criteria=[
            CriterionOutcome(
                name="Concept",
                max_marks=2,
                awarded_marks=2,
                satisfied=True,
                evidence=["a sentence the student never wrote"],
            )
        ],
    )
    validation = validate_evaluation(
        result,
        max_marks=2,
        criteria_scheme=[{"name": "Concept", "max_marks": 2}],
        transcript="The student wrote a different sentence.",
    )
    assert validation.result.criteria[0].awarded_marks == 0
    assert validation.is_valid is False
    assert any("verbatim" in flag.lower() for flag in validation.result.flags)


async def test_budget_cap_and_kill_switch(db, monkeypatch):
    # A minimal exam row is enough for the policy/budget service.
    from app.models.exam import Exam
    from tests.test_university_flow import _institution

    inst = await _institution(db, name="Budget University", slug="budget-university")
    exam = Exam(
        owner_id=uuid.uuid4(),
        institution_id=inst.id,
        title="Budget exam",
        subject="Testing",
        status=ExamStatus.ACTIVE,
    )
    db.add(exam)
    await db.flush()

    monkeypatch.setattr(settings, "ai_provider_kill_switch", "gemini")
    with pytest.raises(AIProviderError, match="kill switch"):
        cost_service.assert_provider_allowed(exam, "gemini")

    exam.processing_policy = ProcessingPolicy.LOCAL_ONLY
    with pytest.raises(AIProviderError, match="local-only"):
        cost_service.assert_provider_allowed(exam, "openai")
    cost_service.assert_provider_allowed(exam, "ollama")

    db.add(
        ProviderUsage(
            exam_id=exam.id,
            stage="ocr",
            provider="ollama",
            model="local",
            prompt_version="test",
            estimated_cost_usd=Decimal("1.000000"),
        )
    )
    await db.flush()
    monkeypatch.setattr(settings, "ai_exam_budget_usd", 0.5)
    with pytest.raises(AIProviderError, match="budget cap"):
        await cost_service.assert_budget(db, exam_id=exam.id, batch_id=None)


def test_mock_provider_cannot_be_selected_in_production(monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    with pytest.raises(AIProviderError, match="only allowed in the test suite"):
        build_provider("mock")


async def test_paused_budget_blocks_calls(db, monkeypatch):
    from app.models.usage import ApiBudget
    from tests.test_university_flow import _institution

    inst = await _institution(db, name="Pause University", slug="pause-university")
    from datetime import UTC, datetime

    budget = ApiBudget(
        institution_id=inst.id,
        scope="month",
        period=datetime.now(UTC).strftime("%Y-%m"),
        limit_usd=Decimal("100"),
        spent_usd=Decimal("0"),
        paused=True,
    )
    db.add(budget)
    await db.flush()
    monkeypatch.setattr(settings, "ai_provider_kill_switch", "")
    monkeypatch.setattr(settings, "ai_monthly_budget_usd", 0)
    with pytest.raises(AIProviderError, match="paused"):
        await cost_service.assert_budget(db, exam_id=None, batch_id=None)


async def test_unprovisioned_legacy_account_is_denied_in_production(client, db, monkeypatch):
    from tests.conftest import auth_header, register_and_login

    data = await register_and_login(client)
    headers = auth_header(data["access_token"])
    monkeypatch.setattr(settings, "environment", "production")
    resp = await client.post(
        "/api/exams",
        json={"title": "Legacy", "subject": "None", "status": "draft"},
        headers=headers,
    )
    assert resp.status_code == 403, resp.text


async def test_provisioned_owner_cannot_exceed_role_permissions(client, db):
    from app.models.exam import Exam

    team = await _team(client, db, suffix="h")
    exam = await _locked_exam(client, team["cell_headers"])
    await _assign(
        client,
        exam_id=exam["id"],
        headers=team["cell_headers"],
        user_id=team["teacher"].id,
        role="teacher",
    )
    # Simulate a legacy exam whose ownership moved to a provisioned teacher.
    row = await db.get(Exam, uuid.UUID(exam["id"]))
    row.owner_id = team["teacher"].id
    await db.commit()
    publish = await client.post(
        f"/api/exams/{exam['id']}/publish", json={}, headers=team["teacher_headers"]
    )
    assert publish.status_code == 403, publish.text


async def test_institution_admin_cannot_provision_legacy_superuser(client, db):
    from tests.test_university_flow import _institution, _login, _provision

    inst = await _institution(db, name="Admin University", slug="admin-university")
    admin = await _provision(
        db, institution=inst, role=UserRole.INSTITUTION_ADMIN, email="admin@test.edu"
    )
    headers = await _login(client, admin.email)
    resp = await client.post(
        "/api/admin/users",
        json={
            "email": "shadow@test.edu",
            "full_name": "Shadow Admin",
            "password": "Shadow!2026",
            "role": "admin",
        },
        headers=headers,
    )
    assert resp.status_code == 403, resp.text


async def test_all_evaluation_failures_reach_the_exception_queue(client, db, monkeypatch):
    from app.ai.base import AIProviderError
    from app.models.batch import ExceptionRecord
    from app.services import evaluation_service
    from tests.test_university_flow import _process_batch

    team = await _team(client, db, suffix="i")
    exam = await _locked_exam(client, team["cell_headers"])
    await _assign(
        client,
        exam_id=exam["id"],
        headers=team["cell_headers"],
        user_id=team["uploader"].id,
        role="uploader",
    )
    batch_id = await _batch_with_two_scripts(
        client,
        exam=exam,
        uploader_headers=team["uploader_headers"],
        teacher_headers=team["teacher_headers"],
    )

    class FailingEvaluator:
        name = "mock"
        model = "checkr-mock-vision"
        is_mock = True

        async def evaluate_answer(self, context, *, prompt_version):
            raise AIProviderError("provider is down", retryable=True, kind="unavailable")

    monkeypatch.setattr(evaluation_service, "get_provider", lambda: FailingEvaluator())
    await _process_batch(db, batch_id)

    scripts = (
        await db.execute(select(BatchScript).where(BatchScript.batch_id == uuid.UUID(batch_id)))
    ).scalars().all()
    assert scripts and all(script.status == ScriptStatus.EXCEPTION for script in scripts)
    exceptions = (
        await db.execute(
            select(ExceptionRecord).where(ExceptionRecord.batch_id == uuid.UUID(batch_id))
        )
    ).scalars().all()
    assert exceptions
    batch = await batch_service.get_batch(db, uuid.UUID(batch_id))
    await db.refresh(batch)
    assert batch.status.value == "ready_for_review"


async def test_dual_exam_assignment_does_not_break_access(client, db):
    from app.db.enums import AssignmentRole
    from app.models.governance import ExamAssignment

    team = await _team(client, db, suffix="j")
    exam = await _locked_exam(client, team["cell_headers"])
    db.add(
        ExamAssignment(
            exam_id=uuid.UUID(exam["id"]),
            user_id=team["teacher"].id,
            role=AssignmentRole.TEACHER,
        )
    )
    db.add(
        ExamAssignment(
            exam_id=uuid.UUID(exam["id"]),
            user_id=team["teacher"].id,
            role=AssignmentRole.CHIEF_EXAMINER,
        )
    )
    await db.commit()
    resp = await client.get(f"/api/exams/{exam['id']}", headers=team["teacher_headers"])
    assert resp.status_code == 200, resp.text
    queue = await client.get("/api/reviews/queue", headers=team["teacher_headers"])
    assert queue.status_code == 200, queue.text


async def test_publication_readiness_accepts_a_reviewed_legacy_submission(client, db):
    from app.db.enums import AnswerStatus, SubmissionStatus
    from app.models.answer import Answer
    from app.models.exam import Exam
    from app.models.submission import Submission
    from app.services import publication_service
    from tests.test_university_flow import _locked_exam, _team

    team = await _team(client, db, suffix="k")
    exam = await _locked_exam(client, team["cell_headers"])
    row = await db.get(Exam, uuid.UUID(exam["id"]))
    question_id = uuid.UUID(exam["questions"][0]["id"])
    submission = Submission(
        exam_id=row.id,
        created_by_id=team["cell"].id,
        student_name="Legacy Candidate",
        student_roll="LEG-001",
        status=SubmissionStatus.REVIEWED,
        review_state="submitted",
        page_count=1,
    )
    db.add(submission)
    await db.flush()
    db.add(
        Answer(
            submission_id=submission.id,
            question_id=question_id,
            transcription="A reviewed legacy answer.",
            max_marks=exam["questions"][0]["max_marks"],
            ai_score=1,
            teacher_score=1,
            final_score=1,
            is_reviewed=True,
            status=AnswerStatus.REVIEWED,
        )
    )
    await db.commit()
    state = await publication_service.readiness(db, row)
    assert state["total_scripts"] == 1
    assert state["review_complete"] == 1
    assert state["ready"] is True, state["reasons"]


async def test_usage_is_limited_to_operator_and_institution_admin(client, db):
    from tests.test_university_flow import _institution, _login, _provision

    inst = await _institution(db, name="Usage University", slug="usage-university")
    admin = await _provision(
        db, institution=inst, role=UserRole.INSTITUTION_ADMIN, email="usage-admin@test.edu"
    )
    chief = await _provision(
        db, institution=inst, role=UserRole.CHIEF_EXAMINER, email="usage-chief@test.edu"
    )
    admin_headers = await _login(client, admin.email)
    chief_headers = await _login(client, chief.email)
    assert (await client.get("/api/system/usage", headers=admin_headers)).status_code == 200
    assert (await client.get("/api/system/usage", headers=chief_headers)).status_code == 403
