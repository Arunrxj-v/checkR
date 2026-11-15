"""Dual-model provenance and OCR/evaluation stage separation.

Verifies that the answer payload carries real provenance for both models,
that OCR results are only reused for the same model (never stale output from
a different run), and that a failed evaluation never destroys completed OCR.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select

from app.ai.base import AIProviderError
from app.ai.types import EvaluationContext, OCRPageResult
from app.models.answer import OCRResult
from app.models.submission import SubmissionPage
from app.services import evaluation_service, processing_service
from tests.test_review_results import _answers, _processed_submission


async def test_answer_detail_reports_ocr_and_evaluation_provenance(client, db):
    headers, exam, submission = await _processed_submission(client, db)
    answers = await _answers(db, submission["id"])
    answer = answers[0]
    page = (
        (
            await db.execute(
                select(SubmissionPage)
                .where(SubmissionPage.submission_id == uuid.UUID(submission["id"]))
                .order_by(SubmissionPage.page_number)
            )
        )
        .scalars()
        .first()
    )
    assert page is not None

    # Make the answer map to a page the way detection records it (the mock
    # pipeline detects no bounding boxes), then re-evaluate so provenance is
    # recorded against the OCR pass that produced the transcription.
    answer.detection_meta = {
        **(answer.detection_meta or {}),
        "source_pages": [page.page_number],
    }
    await db.flush()
    evaluation = await evaluation_service.evaluate_answer(
        db, answer=answer, question=answer.question, force=True
    )
    assert evaluation is not None
    await db.flush()

    resp = await client.get(f"/api/answers/{answer.id}", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    ocr = body["ocr"]
    assert ocr is not None
    assert ocr["provider"] == "mock"
    assert ocr["model"] == "checkr-mock-vision"
    assert ocr["prompt_version"] == "handwriting_v3"
    assert ocr["is_mock"] is True
    assert ocr["completed_at"]

    body_eval = body["evaluation"]
    assert body_eval["provider"] == "mock"
    # The evaluation names the OCR model whose text it graded.
    assert body_eval["ocr_model"] == ocr["model"]
    assert body_eval["ocr_completed_at"]
    assert body_eval["evaluation_completed_at"]
    assert body_eval["is_mock"] is True
    # A mock evaluation is clearly not live inference.
    assert body_eval["model"] == "checkr-mock-vision"

    # Every award is backed by a verbatim quote; partial awards list what is
    # missing. Mock output is honest about it too, so demo data isn't flagged.
    awarded = [c for c in body_eval["criteria"] if c["awarded_marks"] > 0]
    assert awarded
    for criterion in awarded:
        assert criterion["evidence"], criterion
    for criterion in body_eval["criteria"]:
        if criterion["awarded_marks"] < criterion["max_marks"]:
            assert criterion["missing_elements"], criterion


async def test_ocr_rows_are_reused_only_for_the_same_model(db, client, monkeypatch):
    """Switching OCR models must re-read the page, not serve stale text."""
    headers, exam, submission = await _processed_submission(client, db)
    page = (
        (
            await db.execute(
                select(SubmissionPage).order_by(SubmissionPage.page_number)
            )
        )
        .scalars()
        .first()
    )

    class StubProvider:
        name = "ollama"
        model = "stub-evaluation"
        ocr_model = "a-different-ocr-model"

        def __init__(self) -> None:
            self.calls = 0

        async def transcribe_page(
            self, image, *, page_number, prompt_version, previous_context=None
        ) -> OCRPageResult:
            self.calls += 1
            return OCRPageResult(
                text="fresh transcription from the new model",
                confidence=0.91,
                model=self.ocr_model,
                provider="ollama",
                prompt_version=prompt_version,
                duration_ms=123,
            )

    stub = StubProvider()
    monkeypatch.setattr(processing_service, "get_provider", lambda: stub)

    text = await processing_service._transcribe_page(db, page)
    assert stub.calls == 1
    assert text == "fresh transcription from the new model"

    # Same model, same prompt version -> stored output is reused, no inference.
    again = await processing_service._transcribe_page(db, page)
    assert stub.calls == 1
    assert again == text

    rows = (
        (await db.execute(select(OCRResult).where(OCRResult.page_id == page.id)))
        .scalars()
        .all()
    )
    new_rows = [r for r in rows if r.model == "a-different-ocr-model"]
    assert len(new_rows) == 1
    assert new_rows[0].duration_ms == 123
    # The previous model's row is retained (audit), never silently overwritten.
    assert any(r.model == "checkr-mock-vision" for r in rows)


async def test_failed_evaluation_keeps_completed_ocr(db, client):
    """An evaluation failure must never lose the OCR that already succeeded."""
    headers, exam, submission = await _processed_submission(client, db)
    answer = (await _answers(db, submission["id"]))[0]
    ocr_before = (
        (await db.execute(select(OCRResult).order_by(OCRResult.id))).scalars().all()
    )
    assert ocr_before
    before = [(row.id, row.text, row.prompt_version) for row in ocr_before]

    class FailingProvider:
        name = "ollama"
        model = "qwen2.5:1.5b"
        ocr_model = "qwen3-vl:2b-instruct-q4_K_M"

        async def accepts_evaluation_images(self) -> bool:
            return False

        async def evaluate_answer(self, context: EvaluationContext, *, prompt_version):
            raise AIProviderError(
                "model runner crashed", retryable=True, kind="inference"
            )

    evaluation = await evaluation_service.evaluate_answer(
        db,
        answer=answer,
        question=answer.question,
        force=True,
        provider=FailingProvider(),
    )
    assert evaluation is None

    db.expire_all()
    ocr_after = (
        (await db.execute(select(OCRResult).order_by(OCRResult.id))).scalars().all()
    )
    assert [(row.id, row.text, row.prompt_version) for row in ocr_after] == before
    # The page stays OCR_DONE so the pipeline can resume at evaluation.
    pages = (
        (
            await db.execute(
                select(SubmissionPage).where(
                    SubmissionPage.id.in_({row.page_id for row in ocr_after})
                )
            )
        )
        .scalars()
        .all()
    )
    assert pages
    assert all(page.status.value == "ocr_done" for page in pages)


async def test_resume_after_ocr_keeps_existing_transcription(db, client, monkeypatch):
    """Re-running processing reuses OCR instead of re-reading completed pages."""
    headers, exam, submission = await _processed_submission(client, db)
    page = (
        (
            await db.execute(
                select(SubmissionPage).order_by(SubmissionPage.page_number)
            )
        )
        .scalars()
        .first()
    )
    stored = (
        await db.execute(
            select(OCRResult)
            .where(OCRResult.page_id == page.id)
            .order_by(OCRResult.created_at.desc())
        )
    ).scalars().first()
    original_text = stored.text

    class NoInferenceProvider:
        name = "ollama"
        model = "qwen2.5:1.5b"
        ocr_model = "checkr-mock-vision"

        async def transcribe_page(self, *args, **kwargs):  # pragma: no cover
            raise AssertionError("OCR must not run again for a completed page")

    monkeypatch.setattr(
        processing_service, "get_provider", lambda: NoInferenceProvider()
    )
    text = await processing_service._transcribe_page(db, page)
    assert text == original_text
    assert uuid.UUID(str(page.submission_id)) == uuid.UUID(submission["id"])
