"""Exam assignments, rubric versions, publication and revaluation records."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, JSONType, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.enums import (
    AssignmentRole,
    PublicationStatus,
    RevaluationStatus,
    RubricExtractionStatus,
    RubricStatus,
)


class ExamAssignment(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "exam_assignments"
    __table_args__ = (
        UniqueConstraint("exam_id", "user_id", "role", name="uq_exam_assignment_role"),
    )

    exam_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[AssignmentRole] = mapped_column(
        SAEnum(AssignmentRole, native_enum=False, length=32), nullable=False
    )
    assigned_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )


class RubricVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "rubric_versions"
    __table_args__ = (
        UniqueConstraint("exam_id", "version", name="uq_rubric_version_exam_version"),
    )

    exam_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[RubricStatus] = mapped_column(
        SAEnum(RubricStatus, native_enum=False, length=20),
        default=RubricStatus.DRAFT,
        nullable=False,
        index=True,
    )
    snapshot: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    locked_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    locked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class ExamSession(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "exam_sessions"
    __table_args__ = (
        UniqueConstraint("exam_id", "label", name="uq_exam_session_label"),
    )

    exam_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    institution_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("institutions.id", ondelete="SET NULL"), index=True
    )
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    semester: Mapped[str | None] = mapped_column(String(40))
    exam_date: Mapped[dt.date | None] = mapped_column(Date)
    max_marks: Mapped[Decimal | None] = mapped_column(Numeric(9, 2))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )



class ResultPublication(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "result_publications"
    __table_args__ = (
        UniqueConstraint("exam_id", "version", name="uq_publication_exam_version"),
    )

    exam_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    institution_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("institutions.id", ondelete="SET NULL"), index=True
    )
    status: Mapped[PublicationStatus] = mapped_column(
        SAEnum(PublicationStatus, native_enum=False, length=20),
        default=PublicationStatus.DRAFT,
        nullable=False,
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    published_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    reopened_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    reopened_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    reopen_reason: Mapped[str | None] = mapped_column(Text)


class PublishedResult(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "published_results"
    __table_args__ = (
        UniqueConstraint("publication_id", "submission_id", name="uq_published_result_submission"),
    )

    publication_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("result_publications.id", ondelete="CASCADE"), index=True
    )
    submission_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("submissions.id", ondelete="CASCADE"), index=True
    )
    student_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    student_roll: Mapped[str | None] = mapped_column(String(60), index=True)
    total_marks: Mapped[Decimal] = mapped_column(Numeric(9, 2), nullable=False)
    max_marks: Mapped[Decimal] = mapped_column(Numeric(9, 2), nullable=False)
    percentage: Mapped[float | None] = mapped_column()


class RevaluationRequest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "revaluation_requests"
    __table_args__ = (
        UniqueConstraint(
            "publication_id", "student_user_id", name="uq_revaluation_publication_student"
        ),
    )

    publication_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("result_publications.id", ondelete="CASCADE"), index=True
    )
    exam_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    student_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    student_roll: Mapped[str] = mapped_column(String(60), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[RevaluationStatus] = mapped_column(
        SAEnum(RevaluationStatus, native_enum=False, length=20),
        default=RevaluationStatus.REQUESTED,
        nullable=False,
        index=True,
    )
    resolved_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))

    publication: Mapped[ResultPublication] = relationship()


class RubricExtraction(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Staging record for a question-paper/answer-key extraction draft.

    Extracted questions are never written to ``questions`` until the exam cell
    explicitly applies the draft. The raw provider response and the validated
    draft are kept separately.
    """

    __tablename__ = "rubric_extractions"

    exam_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[RubricExtractionStatus] = mapped_column(
        SAEnum(RubricExtractionStatus, native_enum=False, length=20),
        default=RubricExtractionStatus.QUEUED,
        nullable=False,
        index=True,
    )
    source_document_ids: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    provider: Mapped[str | None] = mapped_column(String(60))
    model: Mapped[str | None] = mapped_column(String(160))
    prompt_version: Mapped[str | None] = mapped_column(String(60))
    extraction_mode: Mapped[str] = mapped_column(
        String(20), default="single_pass", nullable=False
    )
    raw_response: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    parsed_json: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    warnings: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    confidence: Mapped[float | None] = mapped_column()
    error: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    applied_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
