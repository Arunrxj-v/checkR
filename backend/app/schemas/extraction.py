"""Schemas for rubric extraction drafts and review/apply actions."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Literal

from pydantic import BaseModel, Field

from app.db.enums import RubricExtractionStatus
from app.schemas.common import ORMModel

SourceMatch = Literal["exact", "normalized", "fuzzy", "missing"]


class SourceReference(BaseModel):
    document: Literal["question_paper", "answer_key"]
    page: int = Field(ge=1)
    excerpt: str = ""
    #: Filled by validation only. The excerpt itself is never rewritten.
    source_match: SourceMatch | None = None
    source_match_score: float | None = Field(default=None, ge=0, le=1)


class ExtractionCriterion(BaseModel):
    description: str
    max_marks: float
    source: SourceReference | None = None


class ExtractionQuestion(BaseModel):
    number: str = Field(min_length=1, max_length=20)
    text: str = ""
    max_marks: float = 0
    question_type: str = "other"
    expected_answer: str | None = None
    keywords: list[str] = Field(default_factory=list)
    criteria: list[ExtractionCriterion] = Field(default_factory=list)
    selection_group: str | None = None
    source: SourceReference
    confidence: float = 0
    warnings: list[str] = Field(default_factory=list)


class SelectionRule(BaseModel):
    group: str
    choose: int = Field(ge=0)
    of: int = Field(ge=0)
    marks: float | None = None


class ExtractionExam(BaseModel):
    title: str | None = None
    subject: str | None = None
    total_marks: float | None = None


class RubricDraft(BaseModel):
    exam: ExtractionExam = Field(default_factory=ExtractionExam)
    questions: list[ExtractionQuestion] = Field(default_factory=list)
    selection_rules: list[SelectionRule] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ExtractionValidation(BaseModel):
    valid: bool = False
    requires_override: bool = False
    question_count: int = 0
    computed_total_marks: float = 0
    extraction_mode: Literal["single_pass", "two_pass"] = "single_pass"
    warnings: list[str] = Field(default_factory=list)


class ExtractionUpdate(ORMModel):
    draft: RubricDraft


class ExtractionApply(ORMModel):
    accept_warnings: bool = False
    replace_existing: bool = False


class RubricExtractionOut(ORMModel):
    id: uuid.UUID
    exam_id: uuid.UUID
    status: RubricExtractionStatus
    provider: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    extraction_mode: str | None = None
    confidence: float | None = None
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    draft: RubricDraft | None = None
    validation: ExtractionValidation | None = None
    created_at: dt.datetime
    applied_at: dt.datetime | None = None


class ExtractionStartOut(ORMModel):
    id: uuid.UUID
    exam_id: uuid.UUID
    status: RubricExtractionStatus
    created_at: dt.datetime


class ReplacementBlocker(BaseModel):
    code: str
    message: str
    actions: list[str] = Field(default_factory=list)


class BatchReplacementInfo(BaseModel):
    id: uuid.UUID
    name: str
    status: str
    scripts_total: int = 0
    scripts_with_evaluations: int = 0
    scripts_with_teacher_reviews: int = 0
    active: bool = False
    can_delete: bool = False


class RubricReplacementPreflight(BaseModel):
    can_replace: bool
    scripts_total: int = 0
    scripts_with_evaluations: int = 0
    scripts_with_teacher_reviews: int = 0
    active_batches: int = 0
    blockers: list[ReplacementBlocker] = Field(default_factory=list)
    batches: list[BatchReplacementInfo] = Field(default_factory=list)


class ApplyToNewExamOut(BaseModel):
    new_exam_id: uuid.UUID
    source_exam_id: uuid.UUID
    extraction_id: uuid.UUID
    question_count: int
    total_marks: float
