"""Rubric replacement preflight, clone-to-new-exam and audited batch deletion."""

from __future__ import annotations

import uuid

from sqlalchemy import select

from app.db.enums import UserRole
from app.models.audit import AuditLog
from app.models.batch import BatchScript, ExamBatch
from app.models.submission import Submission
from app.storage import get_storage
from tests.conftest import create_exam_with_questions, pdf_bytes, png_bytes
from tests.test_pipeline import _run_pipeline, _upload
from tests.test_rubric_extraction import (
    AK_TEXT,
    QP_TEXT,
    FakeProvider,
    _exam_with_papers,
    _start_and_process,
)
from tests.test_university_flow import _locked_exam, _login, _provision, _team


async def _upload_papers(client, headers, exam_id: str) -> None:
    for kind, data in (
        ("question_paper", pdf_bytes(["\n".join(QP_TEXT)])),
        ("answer_key", pdf_bytes(["\n".join(AK_TEXT)])),
    ):
        resp = await client.post(
            f"/api/exams/{exam_id}/papers?kind={kind}",
            files={"file": (f"{kind}.pdf", data, "application/pdf")},
            headers=headers,
        )
        assert resp.status_code == 201, resp.text


async def _create_batch_with_script(client, *, exam_id: str, headers):
    batch = await client.post(
        f"/api/exams/{exam_id}/batches",
        json={"name": "Disposable test batch"},
        headers=headers,
    )
    assert batch.status_code == 201, batch.text
    batch_id = batch.json()["id"]
    upload = await client.post(
        f"/api/batches/{batch_id}/scripts",
        files={"files": ("test-script.png", png_bytes(), "image/png")},
        data={"student_roll": "TEST-001"},
        headers=headers,
    )
    assert upload.status_code == 201, upload.text
    script = upload.json()["scripts"][0]
    return batch_id, script["submission_id"], script["id"]


async def test_preflight_is_clear_when_no_scripts_exist(client, db):
    team, exam = await _exam_with_papers(client, db, suffix="rep-clean")
    resp = await client.get(
        f"/api/exams/{exam['id']}/rubric-replacement-preflight",
        headers=team["cell_headers"],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["can_replace"] is True
    assert body["scripts_total"] == 0
    assert body["active_batches"] == 0
    assert body["blockers"] == []


async def test_apply_with_script_returns_structured_409(client, db):
    team, exam = await _exam_with_papers(client, db, suffix="rep-script")
    extraction_id, result = await _start_and_process(
        client, db, team, exam, FakeProvider()
    )
    assert result.status.value == "draft_ready"

    await _upload(
        client,
        team["cell_headers"],
        exam["id"],
        files={"files": ("script.png", png_bytes(), "image/png")},
        data={"student_roll": "REP-001"},
    )
    await db.commit()

    preflight = await client.get(
        f"/api/exams/{exam['id']}/rubric-replacement-preflight",
        headers=team["cell_headers"],
    )
    assert preflight.status_code == 200, preflight.text
    body = preflight.json()
    assert body["can_replace"] is False
    assert body["scripts_total"] == 1
    assert any(blocker["code"] == "scripts_attached" for blocker in body["blockers"])
    actions = {
        action
        for blocker in body["blockers"]
        for action in blocker["actions"]
    }
    assert "apply_to_new_exam" in actions

    applied = await client.post(
        f"/api/exams/{exam['id']}/extractions/{extraction_id}/apply",
        json={"accept_warnings": False, "replace_existing": True},
        headers=team["cell_headers"],
    )
    assert applied.status_code == 409, applied.text
    error = applied.json()["error"]
    assert error["code"] == "rubric_replacement_has_scripts"
    assert error["scripts_total"] == 1
    assert "apply_to_new_exam" in error["actions"]

    detail = await client.get(f"/api/exams/{exam['id']}", headers=team["cell_headers"])
    assert len(detail.json()["questions"]) == 0


async def test_evaluated_script_returns_evaluation_409(client, db):
    team = await _team(client, db, suffix="rep-eval")
    exam = await create_exam_with_questions(client, team["cell_headers"])
    await _upload_papers(client, team["cell_headers"], exam["id"])
    extraction_id, result = await _start_and_process(
        client, db, team, exam, FakeProvider()
    )
    assert result.status.value == "draft_ready"

    submission = await _upload(
        client,
        team["cell_headers"],
        exam["id"],
        files={
            "files": (
                "evaluated.png",
                png_bytes(700, 900, "Q1. SYN SYN-ACK ACK\nQ2. 62 hosts"),
                "image/png",
            )
        },
        data={"student_roll": "REP-EVAL"},
    )
    await _run_pipeline(db, uuid.UUID(submission["id"]))
    await db.commit()

    preflight = await client.get(
        f"/api/exams/{exam['id']}/rubric-replacement-preflight",
        headers=team["cell_headers"],
    )
    body = preflight.json()
    assert body["can_replace"] is False
    assert body["scripts_with_evaluations"] == 1
    assert any(
        blocker["code"] == "scripts_have_evaluations" for blocker in body["blockers"]
    )

    applied = await client.post(
        f"/api/exams/{exam['id']}/extractions/{extraction_id}/apply",
        json={"accept_warnings": False, "replace_existing": True},
        headers=team["cell_headers"],
    )
    assert applied.status_code == 409, applied.text
    error = applied.json()["error"]
    assert error["code"] == "rubric_replacement_has_evaluations"
    assert error["scripts_with_evaluations"] == 1
    assert "delete_test_batch" not in error["actions"]

    detail = await client.get(f"/api/exams/{exam['id']}", headers=team["cell_headers"])
    assert len(detail.json()["questions"]) == 2


async def test_apply_to_new_exam_links_papers_and_copies_no_scripts(client, db):
    team, exam = await _exam_with_papers(client, db, suffix="rep-clone")
    extraction_id, result = await _start_and_process(
        client, db, team, exam, FakeProvider()
    )
    assert result.status.value == "draft_ready"
    await _upload(
        client,
        team["cell_headers"],
        exam["id"],
        files={"files": ("existing.png", png_bytes(), "image/png")},
        data={"student_roll": "REP-CLONE"},
    )
    await db.commit()

    cloned = await client.post(
        f"/api/exams/{exam['id']}/extractions/{extraction_id}/apply-to-new-exam",
        headers=team["cell_headers"],
    )
    assert cloned.status_code == 201, cloned.text
    body = cloned.json()
    new_id = body["new_exam_id"]
    assert body["source_exam_id"] == exam["id"]
    assert body["question_count"] == 3
    assert body["total_marks"] == 12

    new_exam = await client.get(f"/api/exams/{new_id}", headers=team["cell_headers"])
    assert new_exam.status_code == 200, new_exam.text
    detail = new_exam.json()
    assert detail["title"].endswith("(rubric revision)")
    assert detail["rubric_status"] == "draft"
    assert detail["rubric_version"] == 0
    assert detail["total_marks"] == 12
    assert len(detail["questions"]) == 3
    assert detail["has_question_paper"] is True
    assert detail["has_answer_key"] is True

    new_uuid = uuid.UUID(new_id)
    submissions = (
        await db.execute(select(Submission).where(Submission.exam_id == new_uuid))
    ).scalars().all()
    batches = (
        await db.execute(select(ExamBatch).where(ExamBatch.exam_id == new_uuid))
    ).scalars().all()
    assert submissions == []
    assert batches == []

    original = await client.get(f"/api/exams/{exam['id']}", headers=team["cell_headers"])
    assert len(original.json()["questions"]) == 0

    events = (
        await db.execute(
            select(AuditLog).where(
                AuditLog.action == "exam.rubric.applied_to_new_exam"
            )
        )
    ).scalars().all()
    assert events


async def test_delete_test_batch_is_audited_and_removes_storage(client, db):
    team = await _team(client, db, suffix="rep-del")
    exam = await _locked_exam(client, team["cell_headers"])
    batch_id, submission_id, script_id = await _create_batch_with_script(
        client, exam_id=exam["id"], headers=team["cell_headers"]
    )
    submission = await db.get(Submission, uuid.UUID(submission_id))
    assert submission is not None
    storage_key = submission.original_storage_key
    assert storage_key
    assert await get_storage().exists(storage_key)

    wrong = await client.request(
        "DELETE",
        f"/api/batches/{batch_id}",
        json={"confirm": "yes", "reason": "wrong"},
        headers=team["cell_headers"],
    )
    assert wrong.status_code == 400, wrong.text
    assert wrong.json()["error"]["code"] == "confirmation_required"

    deleted = await client.request(
        "DELETE",
        f"/api/batches/{batch_id}",
        json={"confirm": "DELETE", "reason": "Disposable test batch."},
        headers=team["cell_headers"],
    )
    assert deleted.status_code == 200, deleted.text
    result = deleted.json()
    assert result["deleted"] is True
    assert result["scripts_deleted"] == 1
    assert result["submissions_deleted"] == 1
    assert result["objects_deleted"] == 1
    assert result["partial_failure"] is False
    assert result["object_delete_failures"] == []

    db.expire_all()
    assert await db.get(ExamBatch, uuid.UUID(batch_id)) is None
    assert await db.get(BatchScript, uuid.UUID(script_id)) is None
    assert await db.get(Submission, uuid.UUID(submission_id)) is None
    assert not await get_storage().exists(storage_key)

    events = (
        await db.execute(select(AuditLog).where(AuditLog.action == "batch.deleted"))
    ).scalars().all()
    assert events
    assert events[-1].reason == "Disposable test batch."


async def test_delete_batch_with_evaluation_is_refused(client, db):
    team = await _team(client, db, suffix="rep-del-eval")
    exam = await _locked_exam(client, team["cell_headers"])
    batch_id, submission_id, _script_id = await _create_batch_with_script(
        client, exam_id=exam["id"], headers=team["cell_headers"]
    )
    submitted = await client.post(
        f"/api/batches/{batch_id}/submit", headers=team["cell_headers"]
    )
    assert submitted.status_code == 200, submitted.text
    await _run_pipeline(db, uuid.UUID(submission_id))
    await db.commit()

    deleted = await client.request(
        "DELETE",
        f"/api/batches/{batch_id}",
        json={"confirm": "DELETE", "reason": "Should be refused."},
        headers=team["cell_headers"],
    )
    assert deleted.status_code == 409, deleted.text
    error = deleted.json()["error"]
    assert error["code"] == "batch_has_evaluations"
    assert error["scripts_with_evaluations"] >= 1

    db.expire_all()
    assert await db.get(ExamBatch, uuid.UUID(batch_id)) is not None
    assert await db.get(Submission, uuid.UUID(submission_id)) is not None


async def test_preflight_clone_and_delete_permissions(client, db):
    team, exam = await _exam_with_papers(client, db, suffix="rep-perm")
    extraction = await client.post(
        f"/api/exams/{exam['id']}/extractions", headers=team["cell_headers"]
    )
    assert extraction.status_code == 202, extraction.text
    extraction_id = extraction.json()["id"]

    student = await _provision(
        db,
        institution=team["institution"],
        role=UserRole.STUDENT,
        email="rep-student@test.edu",
    )
    student_headers = await _login(client, student.email)

    for headers in (
        team["teacher_headers"],
        team["uploader_headers"],
        student_headers,
    ):
        preflight = await client.get(
            f"/api/exams/{exam['id']}/rubric-replacement-preflight",
            headers=headers,
        )
        assert preflight.status_code in (403, 404), preflight.text
        clone = await client.post(
            f"/api/exams/{exam['id']}/extractions/{extraction_id}/apply-to-new-exam",
            headers=headers,
        )
        assert clone.status_code in (403, 404), clone.text

    locked = await _locked_exam(client, team["cell_headers"])
    batch_id, _submission_id, _script_id = await _create_batch_with_script(
        client, exam_id=locked["id"], headers=team["cell_headers"]
    )
    delete = await client.request(
        "DELETE",
        f"/api/batches/{batch_id}",
        json={"confirm": "DELETE", "reason": "Uploader must not delete."},
        headers=team["uploader_headers"],
    )
    assert delete.status_code in (403, 404), delete.text


async def test_preflight_reports_a_locked_rubric_as_a_blocker(client, db):
    team = await _team(client, db, suffix="rep-locked")
    exam = await _locked_exam(client, team["cell_headers"])
    resp = await client.get(
        f"/api/exams/{exam['id']}/rubric-replacement-preflight",
        headers=team["cell_headers"],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["can_replace"] is False
    assert body["scripts_total"] == 0
    assert any(blocker["code"] == "rubric_locked" for blocker in body["blockers"])
    assert any(
        "apply_to_new_exam" in blocker["actions"] for blocker in body["blockers"]
    )


async def test_delete_batch_with_active_job_is_refused(client, db):
    team = await _team(client, db, suffix="rep-del-active")
    exam = await _locked_exam(client, team["cell_headers"])
    batch_id, _submission_id, _script_id = await _create_batch_with_script(
        client, exam_id=exam["id"], headers=team["cell_headers"]
    )
    submitted = await client.post(
        f"/api/batches/{batch_id}/submit", headers=team["cell_headers"]
    )
    assert submitted.status_code == 200, submitted.text

    preflight = await client.get(
        f"/api/exams/{exam['id']}/rubric-replacement-preflight",
        headers=team["cell_headers"],
    )
    assert preflight.json()["active_batches"] == 1

    deleted = await client.request(
        "DELETE",
        f"/api/batches/{batch_id}",
        json={"confirm": "DELETE", "reason": "Active job must block deletion."},
        headers=team["cell_headers"],
    )
    assert deleted.status_code == 409, deleted.text
    assert deleted.json()["error"]["code"] == "batch_has_active_jobs"
