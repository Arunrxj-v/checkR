"""Domain enumerations shared across models, schemas and services.

Stored as plain strings (``native_enum=False``) so the schema stays portable and
adding a value never requires a PostgreSQL ``ALTER TYPE`` migration.
"""

from __future__ import annotations

from enum import StrEnum as _StrEnum


class StrEnum(_StrEnum):
    """String enum whose ``str()`` is its value (kept as an alias so imports stay stable)."""

    def __str__(self) -> str:  # pragma: no cover - convenience
        return str(self.value)


class UserRole(StrEnum):
    # Target institution roles.
    PLATFORM_OPERATOR = "platform_operator"
    INSTITUTION_ADMIN = "institution_admin"
    EXAM_CELL = "exam_cell"
    UPLOADER = "uploader"
    TEACHER = "teacher"
    CHIEF_EXAMINER = "chief_examiner"
    AUDITOR = "auditor"
    STUDENT = "student"

    # Legacy roles retained so existing rows, tests and deployments keep
    # working. ``admin`` maps to institution administration + legacy exam
    # ownership; ``evaluator`` is a teacher alias.
    ADMIN = "admin"
    EVALUATOR = "evaluator"


#: Roles that may see examination content at all.
EXAM_CONTENT_ROLES = {
    UserRole.EXAM_CELL,
    UserRole.UPLOADER,
    UserRole.TEACHER,
    UserRole.CHIEF_EXAMINER,
    UserRole.AUDITOR,
    UserRole.ADMIN,
    UserRole.EVALUATOR,
}

#: Roles that may never see marks or answer text.
NO_MARKS_ROLES = {
    UserRole.PLATFORM_OPERATOR,
    UserRole.INSTITUTION_ADMIN,
    UserRole.UPLOADER,
    UserRole.STUDENT,
    UserRole.AUDITOR,
}


class RubricStatus(StrEnum):
    DRAFT = "draft"
    LOCKED = "locked"
    SUPERSEDED = "superseded"


class AssignmentRole(StrEnum):
    UPLOADER = "uploader"
    TEACHER = "teacher"
    CHIEF_EXAMINER = "chief_examiner"


class BatchStatus(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    INGESTING = "ingesting"
    OCR_RUNNING = "ocr_running"
    OCR_COMPLETE = "ocr_complete"
    SEGMENTING = "segmenting"
    EVALUATION_RUNNING = "evaluation_running"
    EVALUATION_COMPLETE = "evaluation_complete"
    READY_FOR_REVIEW = "ready_for_review"
    TEACHER_REVIEW = "teacher_review"
    REVIEW_COMPLETE = "review_complete"
    RESULTS_READY = "results_ready"
    PUBLISHED = "published"


class ScriptStatus(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    INGESTING = "ingesting"
    OCR_RUNNING = "ocr_running"
    OCR_COMPLETE = "ocr_complete"
    SEGMENTING = "segmenting"
    EVALUATION_RUNNING = "evaluation_running"
    EVALUATION_COMPLETE = "evaluation_complete"
    READY_FOR_REVIEW = "ready_for_review"
    TEACHER_REVIEW = "teacher_review"
    REVIEW_COMPLETE = "review_complete"
    RESULTS_READY = "results_ready"
    PUBLISHED = "published"
    EXCEPTION = "exception"


_BATCH_PROGRESSION: tuple[BatchStatus, ...] = (
    BatchStatus.DRAFT,
    BatchStatus.SUBMITTED,
    BatchStatus.INGESTING,
    BatchStatus.OCR_RUNNING,
    BatchStatus.OCR_COMPLETE,
    BatchStatus.SEGMENTING,
    BatchStatus.EVALUATION_RUNNING,
    BatchStatus.EVALUATION_COMPLETE,
    BatchStatus.READY_FOR_REVIEW,
    BatchStatus.TEACHER_REVIEW,
    BatchStatus.REVIEW_COMPLETE,
    BatchStatus.RESULTS_READY,
    BatchStatus.PUBLISHED,
)

_SCRIPT_PROGRESSION: tuple[ScriptStatus, ...] = (
    ScriptStatus.DRAFT,
    ScriptStatus.SUBMITTED,
    ScriptStatus.INGESTING,
    ScriptStatus.OCR_RUNNING,
    ScriptStatus.OCR_COMPLETE,
    ScriptStatus.SEGMENTING,
    ScriptStatus.EVALUATION_RUNNING,
    ScriptStatus.EVALUATION_COMPLETE,
    ScriptStatus.READY_FOR_REVIEW,
    ScriptStatus.TEACHER_REVIEW,
    ScriptStatus.REVIEW_COMPLETE,
    ScriptStatus.RESULTS_READY,
    ScriptStatus.PUBLISHED,
)


def can_transition_batch(current: BatchStatus, target: BatchStatus) -> bool:
    """Forward-only batch transitions; same-state is an idempotent no-op."""
    if current == target:
        return True
    try:
        return _BATCH_PROGRESSION.index(target) == _BATCH_PROGRESSION.index(current) + 1
    except ValueError:
        return False


def can_transition_script(current: ScriptStatus, target: ScriptStatus) -> bool:
    if current == target:
        return True
    if target == ScriptStatus.EXCEPTION:
        return True
    try:
        return _SCRIPT_PROGRESSION.index(target) == _SCRIPT_PROGRESSION.index(current) + 1
    except ValueError:
        return False


class ProcessingPolicy(StrEnum):
    LOCAL_ONLY = "local_only"
    HYBRID_OCR_LOCAL = "hybrid_ocr_local"
    HYBRID_ESCALATION = "hybrid_escalation"
    CLOUD_FULL = "cloud_full"


class RubricExtractionStatus(StrEnum):
    QUEUED = "queued"
    EXTRACTING = "extracting"
    PARSING = "parsing"
    VALIDATING = "validating"
    DRAFT_READY = "draft_ready"
    FAILED = "failed"
    APPLIED = "applied"
    DISCARDED = "discarded"


class PublicationStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    REOPENED = "reopened"
    SUPERSEDED = "superseded"


class ExceptionStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    WAIVED = "waived"


class TeacherSubmissionStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    SUBMITTED = "submitted"


class RevaluationStatus(StrEnum):
    REQUESTED = "requested"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    COMPLETED = "completed"


class ExamStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    ARCHIVED = "archived"


class QuestionType(StrEnum):
    SHORT_ANSWER = "short_answer"
    LONG_ANSWER = "long_answer"
    DEFINITION = "definition"
    EXPLANATION = "explanation"
    NUMERICAL = "numerical"
    PROGRAMMING = "programming"
    DIAGRAM = "diagram"
    ESSAY = "essay"
    OTHER = "other"


#: The prompt template family each question type maps to.
PROMPT_FAMILY_BY_QUESTION_TYPE: dict[str, str] = {
    QuestionType.NUMERICAL.value: "numerical",
    QuestionType.PROGRAMMING.value: "programming",
    QuestionType.DIAGRAM.value: "diagram",
}


class SubmissionStatus(StrEnum):
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    OCR_PROCESSING = "ocr_processing"
    ANSWERS_DETECTED = "answers_detected"
    AI_EVALUATING = "ai_evaluating"
    READY_FOR_REVIEW = "ready_for_review"
    REVIEWED = "reviewed"
    COMPLETED = "completed"
    FAILED = "failed"


class PageStatus(StrEnum):
    UPLOADED = "uploaded"
    PREPROCESSED = "preprocessed"
    OCR_DONE = "ocr_done"
    FAILED = "failed"


class AnswerStatus(StrEnum):
    PENDING = "pending"            # detected, awaiting evaluation
    EVALUATING = "evaluating"
    EVALUATED = "evaluated"        # AI produced a result, awaiting teacher
    REVIEWED = "reviewed"          # teacher accepted/overrode
    FLAGGED = "flagged"            # low confidence / needs manual review
    FAILED = "failed"              # evaluation error


class EvaluationStatus(StrEnum):
    VALID = "valid"
    SUPERSEDED = "superseded"
    INVALID = "invalid"


class ConfidenceLevel(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ReviewDecision(StrEnum):
    ACCEPTED = "accepted"
    OVERRIDDEN = "overridden"
    FLAGGED = "flagged"
    UNFLAGGED = "unflagged"


class JobType(StrEnum):
    PROCESS_SUBMISSION = "process_submission"     # pages -> preprocess -> OCR -> segment
    PREPROCESS_PAGE = "preprocess_page"
    OCR_PAGE = "ocr_page"
    SEGMENT_ANSWERS = "segment_answers"
    EVALUATE_ANSWER = "evaluate_answer"
    EVALUATE_SUBMISSION = "evaluate_submission"
    GENERATE_RESULT = "generate_result"
    EXTRACT_RUBRIC = "extract_rubric"


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


def confidence_level_for(value: float | None, high: float, medium: float) -> ConfidenceLevel:
    """Classify a 0-1 confidence score into High / Medium / Low."""
    if value is None:
        return ConfidenceLevel.LOW
    if value >= high:
        return ConfidenceLevel.HIGH
    if value >= medium:
        return ConfidenceLevel.MEDIUM
    return ConfidenceLevel.LOW
