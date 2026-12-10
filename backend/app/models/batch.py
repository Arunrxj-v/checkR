"""Batch intake, per-script state and processing ledgers.

The existing worker queue (``processing_jobs``) remains the execution queue.
``batch_jobs`` is the idempotency/accountability ledger: one row per stage per
script, with a unique idempotency key so a retry cannot double-charge.
"""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, JSONType, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.enums import BatchStatus, ExceptionStatus, ScriptStatus


class ExamBatch(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "exam_batches"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_exam_batch_idempotency_key"),
    )

    institution_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("institutions.id", ondelete="SET NULL"), index=True
    )
    exam_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    rubric_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("rubric_versions.id", ondelete="SET NULL"), index=True
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exam_sessions.id", ondelete="SET NULL"), index=True
    )
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[BatchStatus] = mapped_column(
        SAEnum(BatchStatus, native_enum=False, length=32),
        default=BatchStatus.DRAFT,
        nullable=False,
        index=True,
    )
    submitted_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)

    scripts: Mapped[list[BatchScript]] = relationship(
        back_populates="batch", cascade="all, delete-orphan", order_by="BatchScript.sort_order"
    )
    events: Mapped[list[ProcessingEvent]] = relationship(
        back_populates="batch", cascade="all, delete-orphan"
    )
    exceptions: Mapped[list[ExceptionRecord]] = relationship(
        back_populates="batch", cascade="all, delete-orphan"
    )


class BatchScript(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "batch_scripts"
    __table_args__ = (
        UniqueConstraint("batch_id", "student_roll", name="uq_batch_script_student_roll"),
        UniqueConstraint("submission_id", name="uq_batch_script_submission"),
    )

    batch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exam_batches.id", ondelete="CASCADE"), index=True
    )
    submission_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("submissions.id", ondelete="CASCADE"), index=True
    )
    student_name: Mapped[str | None] = mapped_column(String(200))
    student_roll: Mapped[str | None] = mapped_column(String(60))
    original_filename: Mapped[str | None] = mapped_column(String(400))
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    page_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    missing_pages: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[ScriptStatus] = mapped_column(
        SAEnum(ScriptStatus, native_enum=False, length=32),
        default=ScriptStatus.DRAFT,
        nullable=False,
        index=True,
    )
    assigned_teacher_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    error_message: Mapped[str | None] = mapped_column(Text)

    batch: Mapped[ExamBatch] = relationship(back_populates="scripts")


class BatchJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "batch_jobs"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_batch_job_idempotency_key"),
    )

    batch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exam_batches.id", ondelete="CASCADE"), index=True
    )
    script_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("batch_scripts.id", ondelete="CASCADE"), index=True
    )
    stage: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    processing_job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("processing_jobs.id", ondelete="SET NULL")
    )
    error_message: Mapped[str | None] = mapped_column(Text)


class ProcessingEvent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "processing_events"

    batch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exam_batches.id", ondelete="CASCADE"), index=True
    )
    script_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("batch_scripts.id", ondelete="CASCADE"), index=True
    )
    stage: Mapped[str] = mapped_column(String(40), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(32))
    to_status: Mapped[str | None] = mapped_column(String(32))
    detail: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )

    batch: Mapped[ExamBatch] = relationship(back_populates="events")


class ExceptionRecord(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "exceptions"

    batch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exam_batches.id", ondelete="CASCADE"), index=True
    )
    script_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("batch_scripts.id", ondelete="CASCADE"), index=True
    )
    stage: Mapped[str] = mapped_column(String(40), nullable=False)
    code: Mapped[str] = mapped_column(String(60), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    severity: Mapped[str] = mapped_column(String(20), default="error", nullable=False)
    status: Mapped[ExceptionStatus] = mapped_column(
        SAEnum(ExceptionStatus, native_enum=False, length=20),
        default=ExceptionStatus.OPEN,
        nullable=False,
        index=True,
    )
    resolved_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    resolved_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    resolution_note: Mapped[str | None] = mapped_column(Text)

    batch: Mapped[ExamBatch] = relationship(back_populates="exceptions")
