"""SQLAlchemy models.

Importing this package registers every model on ``Base.metadata`` — required
for Alembic autogenerate and for ``create_all`` in tests.
"""

from app.models.answer import Answer, AnswerRegion, OCRResult
from app.models.audit import AuditLog
from app.models.batch import BatchJob, BatchScript, ExamBatch, ExceptionRecord, ProcessingEvent
from app.models.evaluation import Evaluation, EvaluationCriterion, TeacherReview
from app.models.exam import Exam, MarkingCriterion, Question
from app.models.governance import (
    ExamAssignment,
    ExamSession,
    PublishedResult,
    ResultPublication,
    RevaluationRequest,
    RubricExtraction,
    RubricVersion,
)
from app.models.institution import Institution, Membership
from app.models.job import ProcessingJob
from app.models.review import TeacherSubmission
from app.models.submission import Submission, SubmissionPage
from app.models.usage import ApiBudget, ProviderUsage
from app.models.user import RefreshToken, User

__all__ = [
    "User",
    "RefreshToken",
    "Institution",
    "Membership",
    "Exam",
    "Question",
    "MarkingCriterion",
    "ExamAssignment",
    "ExamSession",
    "RubricVersion",
    "Submission",
    "SubmissionPage",
    "Answer",
    "AnswerRegion",
    "OCRResult",
    "Evaluation",
    "EvaluationCriterion",
    "TeacherReview",
    "AuditLog",
    "ProcessingJob",
    "ExamBatch",
    "BatchScript",
    "BatchJob",
    "ProcessingEvent",
    "ExceptionRecord",
    "ProviderUsage",
    "ApiBudget",
    "TeacherSubmission",
    "ResultPublication",
    "PublishedResult",
    "RevaluationRequest",
    "RubricExtraction",
]
