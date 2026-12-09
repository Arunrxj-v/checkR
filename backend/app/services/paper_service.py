"""Official question-paper and answer-key storage.

Originals are content-addressed and never overwritten. A re-upload with a
different payload produces a new key; the previous object remains in storage
for retention/audit.
"""

from __future__ import annotations

import hashlib

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.exam import Exam
from app.models.user import User
from app.services import audit_service
from app.services.submission_service import UploadError, validate_upload
from app.storage import KeySpace, build_key, get_storage


class PaperError(Exception):
    pass


async def store_paper(
    db: AsyncSession,
    *,
    exam: Exam,
    actor: User,
    kind: str,
    data: bytes,
    filename: str,
    content_type: str | None,
) -> Exam:
    if kind not in ("question_paper", "answer_key"):
        raise PaperError("Unknown paper kind.")
    try:
        verified = validate_upload(data=data, filename=filename, content_type=content_type)
    except UploadError as exc:
        raise PaperError(str(exc)) from exc

    extension = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png"}[verified]
    digest = hashlib.sha256(data).hexdigest()[:16]
    key = build_key(KeySpace.ORIGINAL, f"exam_{exam.id}", f"{kind}_{digest}.{extension}")
    await get_storage().save(key, data, content_type=verified)

    if kind == "question_paper":
        exam.question_paper_storage_key = key
        exam.question_paper_filename = filename[:400]
    else:
        exam.answer_key_storage_key = key
        exam.answer_key_filename = filename[:400]
    await db.flush()

    await audit_service.record(
        db,
        action=f"exam.{kind}.uploaded",
        entity_type="exam",
        actor=actor,
        entity_id=exam.id,
        description=f"Uploaded {kind.replace('_', ' ')} '{filename}'.",
        new_value={"filename": filename, "storage_key": key, "sha256_prefix": digest},
        institution_id=exam.institution_id,
    )
    return exam


async def read_paper(exam: Exam, kind: str) -> tuple[bytes, str, str]:
    if kind == "question_paper":
        key = exam.question_paper_storage_key
        filename = exam.question_paper_filename or "question-paper"
    elif kind == "answer_key":
        key = exam.answer_key_storage_key
        filename = exam.answer_key_filename or "answer-key"
    else:
        raise PaperError("Unknown paper kind.")
    if not key:
        raise PaperError("That paper has not been uploaded.")
    data = await get_storage().read(key)
    content_type = (
        "application/pdf"
        if key.endswith(".pdf")
        else "image/jpeg"
        if key.endswith(".jpg")
        else "image/png"
    )
    return data, content_type, filename
