"""Review queue and submission schemas."""

from __future__ import annotations

import uuid

from pydantic import Field

from app.schemas.common import ORMModel


class ReviewQueueItem(ORMModel):
    script_id: uuid.UUID | None = None
    submission_id: uuid.UUID
    exam_id: uuid.UUID
    exam_title: str
    student_name: str | None = None
    student_roll: str | None = None
    status: str
    page_count: int = 0
    answer_count: int = 0
    reviewed_count: int = 0
    flagged_count: int = 0


class ReviewSubmitRequest(ORMModel):
    note: str | None = Field(default=None, max_length=2000)


class ReviewSubmitOut(ORMModel):
    submission_id: uuid.UUID
    script_id: uuid.UUID | None = None
    status: str
    teacher_total: float
    answer_count: int
