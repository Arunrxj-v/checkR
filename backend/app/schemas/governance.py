"""Schemas for assignments, rubric versions and publication."""

from __future__ import annotations

import datetime as dt
import uuid

from pydantic import Field

from app.db.enums import AssignmentRole, PublicationStatus, RubricStatus
from app.schemas.common import ORMModel


class AssignmentCreate(ORMModel):
    user_id: uuid.UUID
    role: AssignmentRole


class AssignmentOut(ORMModel):
    id: uuid.UUID
    exam_id: uuid.UUID
    user_id: uuid.UUID
    role: AssignmentRole
    user_email: str | None = None
    user_name: str | None = None
    created_at: dt.datetime


class RubricVersionOut(ORMModel):
    id: uuid.UUID
    exam_id: uuid.UUID
    version: int
    status: RubricStatus
    checksum: str
    locked_at: dt.datetime | None = None
    created_at: dt.datetime


class PublicationReadiness(ORMModel):
    exam_id: uuid.UUID
    total_scripts: int = 0
    review_complete: int = 0
    unresolved_exceptions: int = 0
    unreviewed_answers: int = 0
    ready: bool = False
    reasons: list[str] = Field(default_factory=list)


class PublicationOut(ORMModel):
    id: uuid.UUID | None = None
    exam_id: uuid.UUID
    status: PublicationStatus
    version: int = 0
    published_at: dt.datetime | None = None
    reopened_at: dt.datetime | None = None
    reopen_reason: str | None = None
    readiness: PublicationReadiness


class PublishRequest(ORMModel):
    comment: str | None = Field(default=None, max_length=2000)


class ReopenRequest(ORMModel):
    reason: str = Field(min_length=3, max_length=2000)


class PublishedResultOut(ORMModel):
    exam_id: uuid.UUID
    exam_title: str
    student_roll: str | None
    total_marks: float
    max_marks: float
    percentage: float | None
    published_at: dt.datetime | None


class RevaluationCreate(ORMModel):
    reason: str = Field(min_length=3, max_length=2000)


class RevaluationOut(ORMModel):
    id: uuid.UUID
    exam_id: uuid.UUID
    status: str
    reason: str
    created_at: dt.datetime
