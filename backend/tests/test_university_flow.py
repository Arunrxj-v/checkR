"""Target university workflow and negative RBAC cases.

Covers the acceptance path: exam cell creates and locks an exam, uploader
submits a batch, the worker processes it, the assigned teacher reviews and
submits, the exam cell publishes, and the student sees only their own result.
Also asserts the negative cases: uploader cannot read marks, teacher cannot
publish, unassigned teacher cannot open a script, cross-institution reads are
404, and a locked rubric cannot be edited in place.
"""

from __future__ import annotations

import json
import uuid

from sqlalchemy import select

from app.core.security import hash_password
from app.db.enums import UserRole
from app.models.answer import Answer
from app.models.audit import AuditLog
from app.models.batch import BatchScript, ExamBatch, ProcessingEvent
from app.models.institution import Institution, Membership
from app.models.submission import Submission
from app.models.usage import ProviderUsage
from app.models.user import User
from app.services import batch_service
from app.storage import get_storage
from tests.conftest import auth_header, create_exam_with_questions, png_bytes
from tests.test_pipeline import _run_pipeline

PASSWORD = "CheckR!Test2026"


async def _institution(db, name: str = "Test University", slug: str = "test-university"):
    inst = Institution(name=name, slug=slug, is_active=True)
    db.add(inst)
    await db.flush()
    return inst


async def _provision(
    db,
    *,
    institution,
    role: UserRole,
    email: str,
    student_roll: str | None = None,
) -> User:
    user = User(
        email=email,
        full_name=f"{role.value.title()} User",
        hashed_password=hash_password(PASSWORD),
        role=role,
        institution=institution.name,
        institution_id=institution.id,
        student_roll=student_roll,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    db.add(
        Membership(
            institution_id=institution.id,
            user_id=user.id,
            role=role,
            is_active=True,
        )
    )
    await db.commit()
    return user


async def _login(client, email: str) -> dict[str, str]:
    resp = await client.post(
        "/api/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert resp.status_code == 200, resp.text
    return auth_header(resp.json()["access_token"])


async def _team(client, db, *, slug="test-university", suffix="a"):
    inst = await _institution(db, name=f"University {suffix}", slug=slug)
    cell = await _provision(
        db, institution=inst, role=UserRole.EXAM_CELL, email=f"cell-{suffix}@test.edu"
    )
    uploader = await _provision(
        db, institution=inst, role=UserRole.UPLOADER, email=f"uploader-{suffix}@test.edu"
    )
    teacher = await _provision(
        db, institution=inst, role=UserRole.TEACHER, email=f"teacher-{suffix}@test.edu"
    )
    other_teacher = await _provision(
        db, institution=inst, role=UserRole.TEACHER, email=f"other-{suffix}@test.edu"
    )
    cell_headers = await _login(client, cell.email)
    uploader_headers = await _login(client, uploader.email)
    teacher_headers = await _login(client, teacher.email)
    other_headers = await _login(client, other_teacher.email)
    return {
        "institution": inst,
        "cell": cell,
        "uploader": uploader,
        "teacher": teacher,
        "other_teacher": other_teacher,
        "cell_headers": cell_headers,
        "uploader_headers": uploader_headers,
        "teacher_headers": teacher_headers,
        "other_headers": other_headers,
    }


async def _locked_exam(client, headers) -> dict:
    exam = await create_exam_with_questions(client, headers)
    lock = await client.post(f"/api/exams/{exam['id']}/rubric/lock", headers=headers)
    assert lock.status_code == 200, lock.text
    assert lock.json()["status"] == "locked"
    return exam


async def _assign(client, *, exam_id, headers, user_id, role) -> dict:
    resp = await client.post(
        f"/api/exams/{exam_id}/assignments",
        json={"user_id": str(user_id), "role": role},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _batch_with_two_scripts(client, *, exam, uploader_headers, teacher_headers):
    batch = await client.post(
        f"/api/exams/{exam['id']}/batches",
        json={"name": "Midterm scripts"},
        headers=uploader_headers,
    )
    assert batch.status_code == 201, batch.text
    batch_id = batch.json()["id"]
    files = [
        ("files", ("alice.png", png_bytes(700, 900), "image/png")),
        ("files", ("bob.png", png_bytes(700, 901), "image/png")),
    ]
    manifest = json.dumps(
        [
            {"filename": "alice.png", "student_name": "Alice", "student_roll": "CS-001"},
            {"filename": "bob.png", "student_name": "Bob", "student_roll": "CS-002"},
        ]
    )
    upload = await client.post(
        f"/api/batches/{batch_id}/scripts",
        files=files,
        data={"manifest": manifest},
        headers=uploader_headers,
    )
    assert upload.status_code == 201, upload.text
    assert len(upload.json()["scripts"]) == 2
    submitted = await client.post(
        f"/api/batches/{batch_id}/submit", headers=uploader_headers
    )
    assert submitted.status_code == 200, submitted.text
    return batch_id


async def _process_batch(db, batch_id: str) -> None:
    scripts = (
        await db.execute(
            select(BatchScript).where(BatchScript.batch_id == uuid.UUID(batch_id))
        )
    ).scalars().all()
    for script in scripts:
        await _run_pipeline(db, script.submission_id)
        await db.commit()


async def _review_and_submit(client, *, submission_id, headers) -> None:
    answers = await client.get(
        f"/api/submissions/{submission_id}/answers", headers=headers
    )
    assert answers.status_code == 200, answers.text
    for answer in answers.json():
        if answer["is_reviewed"]:
            continue
        if answer["ai_score"] is None:
            # Every answer must receive an explicit mark; override is the
            # honest route when the AI could not produce one.
            resp = await client.put(
                f"/api/answers/{answer['id']}/review",
                json={
                    "action": "overridden",
                    "teacher_score": 0,
                    "reason": "No evidence in the manuscript; awarded zero.",
                },
                headers=headers,
            )
        else:
            resp = await client.put(
                f"/api/answers/{answer['id']}/review",
                json={"action": "accepted"},
                headers=headers,
            )
        assert resp.status_code == 200, resp.text
    submit = await client.post(
        f"/api/submissions/{submission_id}/review/submit",
        json={"note": "Reviewed against the official key."},
        headers=headers,
    )
    assert submit.status_code == 200, submit.text


async def test_full_university_workflow_and_student_visibility(client, db):
    team = await _team(client, db)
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
    original_keys = {
        row.id: row.original_storage_key
        for row in (
            await db.execute(
                select(Submission).where(
                    Submission.batch_id == uuid.UUID(batch_id)
                )
            )
        ).scalars().all()
    }
    await _process_batch(db, batch_id)
    # Originals are byte-preserved and never replaced by derivatives.
    for submission_id, key in original_keys.items():
        assert key
        submission = await db.get(Submission, submission_id)
        assert submission is not None
        assert submission.original_storage_key == key
        assert await get_storage().exists(key)

    batch = await db.get(ExamBatch, uuid.UUID(batch_id))
    assert batch is not None
    assert batch.status.value in {"ready_for_review", "teacher_review"}
    assert batch.status.value == "ready_for_review"

    queue = await client.get("/api/reviews/queue", headers=team["teacher_headers"])
    assert queue.status_code == 200, queue.text
    assert len(queue.json()) == 2
    for item in queue.json():
        await _review_and_submit(
            client, submission_id=item["submission_id"], headers=team["teacher_headers"]
        )

    batch = await db.get(ExamBatch, uuid.UUID(batch_id))
    await db.refresh(batch)
    assert batch.status.value in {"review_complete", "results_ready"}

    publish = await client.post(
        f"/api/exams/{exam['id']}/publish",
        json={"comment": "Controller approved."},
        headers=team["cell_headers"],
    )
    assert publish.status_code == 200, publish.text
    assert publish.json()["status"] == "published"

    # A teacher cannot change a mark after publication; the exam cell must
    # reopen the publication first.
    first_submission = queue.json()[0]["submission_id"]
    published_answer = (
        await db.execute(
            select(Answer).where(Answer.submission_id == uuid.UUID(first_submission))
        )
    ).scalars().first()
    post_publish = await client.put(
        f"/api/answers/{published_answer.id}/review",
        json={"action": "overridden", "teacher_score": 0, "reason": "Late change."},
        headers=team["teacher_headers"],
    )
    assert post_publish.status_code == 400, post_publish.text
    post_publish_submit = await client.post(
        f"/api/submissions/{first_submission}/review/submit",
        json={},
        headers=team["teacher_headers"],
    )
    assert post_publish_submit.status_code == 400, post_publish_submit.text
    reprocess = await client.post(
        f"/api/submissions/{first_submission}/process",
        headers=team["uploader_headers"],
    )
    assert reprocess.status_code == 409, reprocess.text

    # Student with roll CS-001 sees only their own result.
    inst = team["institution"]
    alice = await _provision(
        db,
        institution=inst,
        role=UserRole.STUDENT,
        email="alice@test.edu",
        student_roll="CS-001",
    )
    bob = await _provision(
        db,
        institution=inst,
        role=UserRole.STUDENT,
        email="bob@test.edu",
        student_roll="CS-002",
    )
    alice_headers = await _login(client, alice.email)
    bob_headers = await _login(client, bob.email)
    alice_results = await client.get("/api/my/results", headers=alice_headers)
    assert alice_results.status_code == 200, alice_results.text
    assert len(alice_results.json()) == 1
    assert alice_results.json()[0]["student_roll"] == "CS-001"
    assert alice_results.json()[0]["total_marks"] >= 0

    bob_results = await client.get("/api/my/results", headers=bob_headers)
    assert bob_results.status_code == 200
    assert len(bob_results.json()) == 1
    assert bob_results.json()[0]["student_roll"] == "CS-002"

    # A student cannot read the exam record, rubric or another result.
    forbidden = await client.get(f"/api/exams/{exam['id']}", headers=alice_headers)
    assert forbidden.status_code in (403, 404)
    no_other = await client.get(
        f"/api/my/results/{uuid.uuid4()}", headers=alice_headers
    )
    assert no_other.status_code == 404

    # Reopen requires a reason and is audited.
    reopen = await client.post(
        f"/api/exams/{exam['id']}/publication/reopen",
        json={"reason": "Moderation correction requested."},
        headers=team["cell_headers"],
    )
    assert reopen.status_code == 200, reopen.text
    assert reopen.json()["status"] == "reopened"
    after_reopen = await client.get("/api/my/results", headers=alice_headers)
    assert after_reopen.status_code == 200
    assert after_reopen.json() == []

    # Re-submit the reopened reviews and republish. The new version supersedes
    # the old one, so the student sees exactly one live result.
    for item in (
        await client.get("/api/reviews/queue", headers=team["teacher_headers"])
    ).json():
        await _review_and_submit(
            client, submission_id=item["submission_id"], headers=team["teacher_headers"]
        )
    republish = await client.post(
        f"/api/exams/{exam['id']}/publish",
        json={"comment": "Republished after moderation."},
        headers=team["cell_headers"],
    )
    assert republish.status_code == 200, republish.text
    assert republish.json()["version"] == 2
    live = await client.get("/api/my/results", headers=alice_headers)
    assert live.status_code == 200
    assert len(live.json()) == 1

    actions = {
        row.action
        for row in (await db.execute(select(AuditLog))).scalars().all()
    }
    assert "rubric.locked" in actions
    assert "batch.submitted" in actions
    assert "submission.review.submitted" in actions
    assert "results.published" in actions
    assert "results.reopened" in actions
    assert any(action.startswith("answer.review.") for action in actions)

    usage = (await db.execute(select(ProviderUsage))).scalars().all()
    assert usage, "provider usage must be recorded for OCR/evaluation calls"
    assert all(row.estimated_cost_usd is not None for row in usage)

    stages = {
        row.stage
        for row in (await db.execute(select(ProcessingEvent))).scalars().all()
    }
    assert "publication" in stages
    assert "publication_reopen" in stages


async def test_role_negative_cases(client, db):
    team = await _team(client, db, suffix="b")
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
    original_keys = {
        row.id: row.original_storage_key
        for row in (
            await db.execute(
                select(Submission).where(
                    Submission.batch_id == uuid.UUID(batch_id)
                )
            )
        ).scalars().all()
    }
    await _process_batch(db, batch_id)
    # Originals are byte-preserved and never replaced by derivatives.
    for submission_id, key in original_keys.items():
        assert key
        submission = await db.get(Submission, submission_id)
        assert submission is not None
        assert submission.original_storage_key == key
        assert await get_storage().exists(key)

    submission_id = (
        await db.execute(
            select(BatchScript.submission_id).where(
                BatchScript.batch_id == uuid.UUID(batch_id)
            )
        )
    ).scalars().first()

    # Uploader gets exam identity but never the rubric/answer key.
    exam_meta = await client.get(
        f"/api/exams/{exam['id']}", headers=team["uploader_headers"]
    )
    assert exam_meta.status_code == 200, exam_meta.text
    assert exam_meta.json()["questions"] == []
    assert exam_meta.json()["has_answer_key"] is False
    papers = await client.get(
        f"/api/exams/{exam['id']}/papers", headers=team["uploader_headers"]
    )
    assert papers.status_code == 403, papers.text

    # Uploader cannot read marks or review.
    marks = await client.get(
        f"/api/submissions/{submission_id}/result", headers=team["uploader_headers"]
    )
    assert marks.status_code == 403, marks.text
    review_attempt = await client.get(
        f"/api/submissions/{submission_id}/answers", headers=team["uploader_headers"]
    )
    assert review_attempt.status_code == 403, review_attempt.text

    # Teacher cannot publish or create an examination.
    publish = await client.post(
        f"/api/exams/{exam['id']}/publish", json={}, headers=team["teacher_headers"]
    )
    assert publish.status_code == 403, publish.text
    create = await client.post(
        "/api/exams",
        json={"title": "Teacher exam", "subject": "No", "status": "draft"},
        headers=team["teacher_headers"],
    )
    assert create.status_code == 403, create.text
    uploader_create = await client.post(
        "/api/exams",
        json={"title": "Uploader exam", "subject": "No", "status": "draft"},
        headers=team["uploader_headers"],
    )
    assert uploader_create.status_code == 403, uploader_create.text

    # Unassigned teacher sees an empty queue and cannot open the answers.
    queue = await client.get("/api/reviews/queue", headers=team["other_headers"])
    assert queue.status_code == 200
    assert queue.json() == []
    answer = await db.execute(
        select(Answer).where(Answer.submission_id == submission_id)
    )
    answer = answer.scalars().first()
    assert answer is not None
    denied = await client.get(f"/api/answers/{answer.id}", headers=team["other_headers"])
    assert denied.status_code == 404, denied.text

    # Unassigned teacher cannot submit a review.
    submit = await client.post(
        f"/api/submissions/{submission_id}/review/submit",
        json={},
        headers=team["other_headers"],
    )
    assert submit.status_code == 404, submit.text

    # Locked rubric cannot be edited in place.
    question = exam["questions"][0]
    edit = await client.patch(
        f"/api/questions/{question['id']}",
        json={"criteria": [{"name": "Replacement", "max_marks": 1}]},
        headers=team["cell_headers"],
    )
    assert edit.status_code == 409, edit.text

    # A new rubric version reopens editing; re-lock restores the lock.
    new_version = await client.post(
        f"/api/exams/{exam['id']}/rubric/new-version", headers=team["cell_headers"]
    )
    assert new_version.status_code == 409, new_version.text  # active batch

    # Auditor is read-only and receives no exam content by default.
    auditor = await _provision(
        db,
        institution=team["institution"],
        role=UserRole.AUDITOR,
        email="auditor-b@test.edu",
    )
    auditor_headers = await _login(client, auditor.email)
    audited_exam = await client.get(
        f"/api/exams/{exam['id']}", headers=auditor_headers
    )
    assert audited_exam.status_code in (403, 404), audited_exam.text

    # Cross-institution access is 404, not a permission leak.
    other = await _team(client, db, slug="other-university", suffix="c")
    cross = await client.get(
        f"/api/exams/{exam['id']}", headers=other["cell_headers"]
    )
    assert cross.status_code == 404, cross.text


async def test_batch_intake_validation(client, db):
    team = await _team(client, db, suffix="d")
    exam = await create_exam_with_questions(client, team["cell_headers"])

    # Cannot create a batch before the rubric is locked.
    unlocked = await client.post(
        f"/api/exams/{exam['id']}/batches",
        json={"name": "Too early"},
        headers=team["cell_headers"],
    )
    assert unlocked.status_code == 400, unlocked.text

    lock = await client.post(f"/api/exams/{exam['id']}/rubric/lock", headers=team["cell_headers"])
    assert lock.status_code == 200
    await _assign(
        client,
        exam_id=exam["id"],
        headers=team["cell_headers"],
        user_id=team["uploader"].id,
        role="uploader",
    )
    batch = await client.post(
        f"/api/exams/{exam['id']}/batches",
        json={"name": "Validation"},
        headers=team["uploader_headers"],
    )
    assert batch.status_code == 201
    batch_id = batch.json()["id"]

    manifest = json.dumps([{"filename": "a.png", "student_roll": "CS-001"}])
    files = [("files", ("a.png", png_bytes(700, 900), "image/png"))]
    first = await client.post(
        f"/api/batches/{batch_id}/scripts",
        files=files,
        data={"manifest": manifest},
        headers=team["uploader_headers"],
    )
    assert first.status_code == 201, first.text

    # Same roll number is rejected.
    dup = await client.post(
        f"/api/batches/{batch_id}/scripts",
        files=[("files", ("b.png", png_bytes(701, 901), "image/png"))],
        data={"manifest": json.dumps([{"filename": "b.png", "student_roll": "CS-001"}])},
        headers=team["uploader_headers"],
    )
    assert dup.status_code == 400, dup.text

    # Missing roll is rejected at submit.
    unmapped = await client.post(
        f"/api/batches/{batch_id}/scripts",
        files=[("files", ("c.png", png_bytes(702, 902), "image/png"))],
        headers=team["uploader_headers"],
    )
    assert unmapped.status_code == 201, unmapped.text
    submit = await client.post(
        f"/api/batches/{batch_id}/submit", headers=team["uploader_headers"]
    )
    assert submit.status_code == 422
    body = submit.json()["error"]
    assert body["code"] == "batch_has_unmapped_scripts"
    assert any("missing roll" in reason.lower() for reason in body["reasons"])


async def test_context_exception_details_attention_and_retry(client, db):
    team = await _team(client, db, suffix="ctx-attention")
    exam = await _locked_exam(client, team["cell_headers"])
    batch_id = await _batch_with_two_scripts(
        client,
        exam=exam,
        uploader_headers=team["cell_headers"],
        teacher_headers=team["teacher_headers"],
    )
    scripts = (
        await db.execute(
            select(BatchScript).where(BatchScript.batch_id == uuid.UUID(batch_id))
        )
    ).scalars().all()
    assert len(scripts) == 2
    target = scripts[0]
    await batch_service.mark_script_exception(
        db,
        submission_id=target.submission_id,
        stage="process_submission",
        code="context_length",
        message="request (4390 tokens) exceeds the available context size (4096 tokens)",
        details={"requested_tokens": 4390, "context_size": 4096},
    )
    await db.commit()

    detail = await client.get(
        f"/api/batches/{batch_id}", headers=team["cell_headers"]
    )
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["needs_attention"] is True
    assert body["display_status"] == "needs_attention"
    assert body["open_exceptions"] == 1
    assert body["ready_scripts"] < body["total_scripts"]

    exceptions = await client.get(
        f"/api/batches/{batch_id}/exceptions", headers=team["cell_headers"]
    )
    assert exceptions.status_code == 200, exceptions.text
    context = next(
        item for item in exceptions.json() if item["code"] == "context_length"
    )
    assert context["details"] == {"requested_tokens": 4390, "context_size": 4096}

    retry = await client.post(
        f"/api/batches/{batch_id}/scripts/{target.id}/retry",
        headers=team["cell_headers"],
    )
    assert retry.status_code == 200, retry.text
    retried = retry.json()
    assert retried["open_exceptions"] == 0
    assert all(item["status"] != "open" for item in retried["exceptions"])


async def test_teacher_queue_excludes_exception_scripts(client, db):
    team = await _team(client, db, suffix="queue-exception")
    exam = await _locked_exam(client, team["cell_headers"])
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
        uploader_headers=team["cell_headers"],
        teacher_headers=team["teacher_headers"],
    )
    await _process_batch(db, batch_id)
    scripts = (
        await db.execute(
            select(BatchScript).where(BatchScript.batch_id == uuid.UUID(batch_id))
        )
    ).scalars().all()
    assert len(scripts) == 2
    await batch_service.mark_script_exception(
        db,
        submission_id=scripts[0].submission_id,
        stage="process_submission",
        code="job_failed",
        message="Synthetic processing failure.",
    )
    await db.commit()

    queue = await client.get("/api/reviews/queue", headers=team["teacher_headers"])
    assert queue.status_code == 200, queue.text
    items = queue.json()
    assert len(items) == 1
    assert items[0]["status"] == "ready_for_review"
    assert items[0]["submission_id"] != str(scripts[0].submission_id)


async def test_empty_batch_submit_returns_structured_422(client, db):
    team = await _team(client, db, suffix="empty-submit")
    exam = await _locked_exam(client, team["cell_headers"])
    batch = await client.post(
        f"/api/exams/{exam['id']}/batches",
        json={"name": "Empty batch"},
        headers=team["cell_headers"],
    )
    assert batch.status_code == 201, batch.text
    submit = await client.post(
        f"/api/batches/{batch.json()['id']}/submit",
        headers=team["cell_headers"],
    )
    assert submit.status_code == 422, submit.text
    error = submit.json()["error"]
    assert error["code"] == "batch_has_no_scripts"
    assert error["scripts_total"] == 0
    assert "at least one script" in error["message"].lower()
