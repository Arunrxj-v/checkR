"""Rubric snapshotting and locking.

The live ``questions``/``marking_criteria`` rows remain the editable draft.
Locking writes an immutable snapshot to ``rubric_versions`` and blocks further
question/criteria mutation. To change a locked rubric the exam cell must create
a new version (blocked while a batch is in flight), edit, and lock again.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import BatchStatus, RubricStatus
from app.models.batch import ExamBatch
from app.models.exam import Exam
from app.models.governance import RubricVersion
from app.models.user import User
from app.services import audit_service, exam_service


class RubricError(Exception):
    pass


def snapshot_exam(exam: Exam) -> dict:
    return {
        "exam_id": str(exam.id),
        "title": exam.title,
        "subject": exam.subject,
        "total_marks": float(exam.total_marks or 0),
        "selection_rules": list(exam.selection_rules or []),
        "questions": [
            {
                "number": q.number,
                "label": q.label,
                "text": q.text,
                "max_marks": float(q.max_marks),
                "question_type": q.question_type.value,
                "expected_answer": q.expected_answer,
                "keywords": list(q.keywords or []),
                "guidance": q.guidance,
                "source_reference": q.source_reference,
                "order_index": q.order_index,
                "criteria": [
                    {
                        "name": c.name,
                        "description": c.description,
                        "max_marks": float(c.max_marks),
                        "source_reference": c.source_reference,
                        "order_index": c.order_index,
                    }
                    for c in (q.criteria or [])
                ],
            }
            for q in (exam.questions or [])
        ],
    }


def checksum(snapshot: dict) -> str:
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _active_batch_count(db: AsyncSession, exam_id: uuid.UUID) -> int:
    return int(
        (
            await db.execute(
                select(func.count())
                .select_from(ExamBatch)
                .where(
                    ExamBatch.exam_id == exam_id,
                    ExamBatch.status.notin_([BatchStatus.DRAFT, BatchStatus.PUBLISHED]),
                )
            )
        ).scalar_one()
    )


async def list_versions(db: AsyncSession, exam_id: uuid.UUID) -> list[RubricVersion]:
    return list(
        (
            await db.execute(
                select(RubricVersion)
                .where(RubricVersion.exam_id == exam_id)
                .order_by(RubricVersion.version.desc())
            )
        )
        .scalars()
        .all()
    )


async def lock_rubric(
    db: AsyncSession, *, exam: Exam, actor: User
) -> RubricVersion:
    if exam.rubric_status == RubricStatus.LOCKED and exam.rubric_version > 0:
        existing = (
            await db.execute(
                select(RubricVersion).where(
                    RubricVersion.exam_id == exam.id,
                    RubricVersion.version == exam.rubric_version,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing

    problems = exam_service.rubric_problems(exam)
    if problems:
        raise RubricError(" ".join(problems))

    version_number = exam.rubric_version or 1
    snapshot = snapshot_exam(exam)
    digest = checksum(snapshot)
    now = dt.datetime.now(dt.UTC)

    version = (
        await db.execute(
            select(RubricVersion).where(
                RubricVersion.exam_id == exam.id,
                RubricVersion.version == version_number,
            )
        )
    ).scalar_one_or_none()
    if version is None:
        version = RubricVersion(
            exam_id=exam.id,
            version=version_number,
            status=RubricStatus.LOCKED,
            snapshot=snapshot,
            checksum=digest,
            created_by_id=actor.id,
            locked_by_id=actor.id,
            locked_at=now,
        )
        db.add(version)
    else:
        version.status = RubricStatus.LOCKED
        version.snapshot = snapshot
        version.checksum = digest
        version.locked_by_id = actor.id
        version.locked_at = now

    exam.rubric_status = RubricStatus.LOCKED
    exam.rubric_version = version_number
    exam.locked_at = now
    exam.locked_by_id = actor.id
    await db.flush()

    await audit_service.record(
        db,
        action="rubric.locked",
        entity_type="exam",
        actor=actor,
        entity_id=exam.id,
        description=f"Locked rubric version {version_number}.",
        new_value={"version": version_number, "checksum": digest},
        institution_id=exam.institution_id,
    )
    return version


async def create_new_version(
    db: AsyncSession, *, exam: Exam, actor: User
) -> RubricVersion:
    if exam.rubric_status != RubricStatus.LOCKED:
        raise RubricError("The rubric is not locked; edit it directly.")

    active = await _active_batch_count(db, exam.id)
    if active:
        raise RubricError(
            "A batch is in progress. Publish or finish it before creating a new "
            "rubric version."
        )

    # Preserve the locked snapshot; only its lifecycle status changes.
    old = (
        await db.execute(
            select(RubricVersion).where(
                RubricVersion.exam_id == exam.id,
                RubricVersion.status == RubricStatus.LOCKED,
            )
        )
    ).scalars().all()
    for row in old:
        row.status = RubricStatus.SUPERSEDED

    next_version = (exam.rubric_version or 0) + 1
    snapshot = snapshot_exam(exam)
    version = (
        await db.execute(
            select(RubricVersion).where(
                RubricVersion.exam_id == exam.id, RubricVersion.version == next_version
            )
        )
    ).scalar_one_or_none()
    if version is None:
        version = RubricVersion(
            exam_id=exam.id,
            version=next_version,
            status=RubricStatus.DRAFT,
            snapshot=snapshot,
            checksum=checksum(snapshot),
            created_by_id=actor.id,
        )
        db.add(version)
    else:
        version.status = RubricStatus.DRAFT
        version.snapshot = snapshot
        version.checksum = checksum(snapshot)

    exam.rubric_status = RubricStatus.DRAFT
    exam.rubric_version = next_version
    exam.locked_at = None
    exam.locked_by_id = None
    await db.flush()

    await audit_service.record(
        db,
        action="rubric.new_version",
        entity_type="exam",
        actor=actor,
        entity_id=exam.id,
        description=f"Opened rubric version {next_version} for editing.",
        new_value={"version": next_version},
        institution_id=exam.institution_id,
    )
    return version
