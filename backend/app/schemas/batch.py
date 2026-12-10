"""Batch intake, progress and exception schemas."""

from __future__ import annotations

import datetime as dt
import uuid

from pydantic import Field

from app.db.enums import BatchStatus, ExceptionStatus, ScriptStatus
from app.schemas.common import ORMModel


class BatchCreate(ORMModel):
    name: str = Field(min_length=1, max_length=200)
    session_id: uuid.UUID | None = None


class BatchScriptOut(ORMModel):
    id: uuid.UUID
    submission_id: uuid.UUID
    student_name: str | None = None
    student_roll: str | None = None
    page_count: int = 0
    missing_pages: list[int] = Field(default_factory=list)
    sort_order: int = 0
    status: ScriptStatus
    assigned_teacher_id: uuid.UUID | None = None
    error_message: str | None = None
    original_filename: str | None = None


class ExceptionOut(ORMModel):
    id: uuid.UUID
    batch_id: uuid.UUID
    script_id: uuid.UUID | None = None
    stage: str
    code: str
    message: str
    details: dict = Field(default_factory=dict)
    severity: str
    status: ExceptionStatus
    resolution_note: str | None = None
    created_at: dt.datetime


class BatchOut(ORMModel):
    id: uuid.UUID
    exam_id: uuid.UUID
    name: str
    status: BatchStatus
    display_status: str | None = None
    needs_attention: bool = False
    open_exceptions: int = 0
    total_scripts: int = 0
    ready_scripts: int = 0
    exception_scripts: int = 0
    submitted_at: dt.datetime | None = None
    completed_at: dt.datetime | None = None
    created_at: dt.datetime


class BatchDetail(BatchOut):
    scripts: list[BatchScriptOut] = Field(default_factory=list)
    exceptions: list[ExceptionOut] = Field(default_factory=list)


class BatchProgress(ORMModel):
    batch_id: uuid.UUID
    status: BatchStatus
    display_status: str | None = None
    needs_attention: bool = False
    total_scripts: int = 0
    ready_scripts: int = 0
    by_status: dict[str, int] = Field(default_factory=dict)
    open_exceptions: int = 0
    updated_at: dt.datetime


class ScriptUpdate(ORMModel):
    student_name: str | None = Field(default=None, max_length=200)
    student_roll: str | None = Field(default=None, max_length=60)
    page_count: int | None = Field(default=None, ge=0, le=1000)
    missing_pages: list[int] | None = None
    sort_order: int | None = None
    assigned_teacher_id: uuid.UUID | None = None


class ManifestEntry(ORMModel):
    filename: str
    student_name: str | None = None
    student_roll: str | None = None
    page_count: int | None = Field(default=None, ge=0, le=1000)
    missing_pages: list[int] = Field(default_factory=list)


class ExceptionResolve(ORMModel):
    resolution_note: str = Field(min_length=3, max_length=2000)


class BatchDeleteRequest(ORMModel):
    """Explicit, typed confirmation for deleting a test/empty batch."""

    confirm: str = Field(min_length=1, max_length=80)
    reason: str | None = Field(default=None, max_length=1000)


class BatchDeleteOut(ORMModel):
    batch_id: uuid.UUID
    deleted: bool
    scripts_deleted: int = 0
    submissions_deleted: int = 0
    pages_deleted: int = 0
    answers_deleted: int = 0
    evaluations_deleted: int = 0
    teacher_reviews_deleted: int = 0
    objects_deleted: int = 0
    object_delete_failures: list[str] = Field(default_factory=list)
    partial_failure: bool = False
