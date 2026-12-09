"""Teacher review submission records.

A teacher's review is complete only when they explicitly submit it. The
individual ``teacher_reviews`` rows remain the immutable decision ledger; this
table records the review session and the submitted total.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Numeric, String, UniqueConstraint, Uuid
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.enums import TeacherSubmissionStatus


class TeacherSubmission(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "teacher_submissions"
    __table_args__ = (
        UniqueConstraint("script_id", "teacher_id", name="uq_teacher_submission_script_teacher"),
    )

    script_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("batch_scripts.id", ondelete="CASCADE"), index=True
    )
    submission_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("submissions.id", ondelete="CASCADE"), index=True
    )
    teacher_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[TeacherSubmissionStatus] = mapped_column(
        SAEnum(TeacherSubmissionStatus, native_enum=False, length=20),
        default=TeacherSubmissionStatus.IN_PROGRESS,
        nullable=False,
        index=True,
    )
    submitted_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    total_score: Mapped[Decimal | None] = mapped_column(Numeric(9, 2))
    note: Mapped[str | None] = mapped_column(String(2000))
