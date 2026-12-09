"""university tenancy, rubric locking, batches, assignments and publication

Additive revision. No existing table is dropped, renamed or retyped. Legacy
rows keep null institution/assignment links and continue to work through the
owner-scoped compatibility path.

Revision ID: f4b7c2d91e60
Revises: c9f1d2a74b08
Create Date: 2026-12-09 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f4b7c2d91e60"
down_revision: str | None = "c9f1d2a74b08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RUBRIC = sa.Enum("DRAFT", "LOCKED", "SUPERSEDED", name="rubricstatus", native_enum=False, length=20)
_BATCH = sa.Enum(
    "DRAFT",
    "SUBMITTED",
    "INGESTING",
    "OCR_RUNNING",
    "OCR_COMPLETE",
    "SEGMENTING",
    "EVALUATION_RUNNING",
    "EVALUATION_COMPLETE",
    "READY_FOR_REVIEW",
    "TEACHER_REVIEW",
    "REVIEW_COMPLETE",
    "RESULTS_READY",
    "PUBLISHED",
    name="batchstatus",
    native_enum=False,
    length=32,
)
_SCRIPT = sa.Enum(
    "DRAFT",
    "SUBMITTED",
    "INGESTING",
    "OCR_RUNNING",
    "OCR_COMPLETE",
    "SEGMENTING",
    "EVALUATION_RUNNING",
    "EVALUATION_COMPLETE",
    "READY_FOR_REVIEW",
    "TEACHER_REVIEW",
    "REVIEW_COMPLETE",
    "RESULTS_READY",
    "PUBLISHED",
    "EXCEPTION",
    name="scriptstatus",
    native_enum=False,
    length=32,
)
_ASSIGNMENT = sa.Enum(
    "UPLOADER", "TEACHER", "CHIEF_EXAMINER", name="assignmentrole", native_enum=False, length=32
)
_POLICY = sa.Enum(
    "LOCAL_ONLY",
    "HYBRID_OCR_LOCAL",
    "HYBRID_ESCALATION",
    "CLOUD_FULL",
    name="processingpolicy",
    native_enum=False,
    length=32,
)
_PUBLICATION = sa.Enum(
    "DRAFT",
    "PUBLISHED",
    "REOPENED",
    "SUPERSEDED",
    name="publicationstatus",
    native_enum=False,
    length=20,
)
_EXCEPTION = sa.Enum("OPEN", "RESOLVED", "WAIVED", name="exceptionstatus", native_enum=False, length=20)
_TEACHER_SUB = sa.Enum(
    "IN_PROGRESS", "SUBMITTED", name="teachersubmissionstatus", native_enum=False, length=20
)
_REVALUATION = sa.Enum(
    "REQUESTED", "ACCEPTED", "REJECTED", "COMPLETED",
    name="revaluationstatus", native_enum=False, length=20,
)


def _is_sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


def _create_fk(name, source, referent, local_cols, remote_cols, ondelete=None):
    """Create an FK on PostgreSQL; SQLite tests use create_all instead."""
    if not _is_sqlite():
        op.create_foreign_key(name, source, referent, local_cols, remote_cols, ondelete=ondelete)


def _drop_fk(name, table, type_="foreignkey"):
    if not _is_sqlite():
        op.drop_constraint(name, table, type_=type_)


def upgrade() -> None:
    # --- institutions and membership ------------------------------------- #
    op.create_table(
        "institutions",
        sa.Column("name", sa.String(length=250), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("retention_days", sa.Integer(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_institutions")),
        sa.UniqueConstraint("slug", name=op.f("uq_institutions_slug")),
    )
    op.create_index(op.f("ix_institutions_slug"), "institutions", ["slug"], unique=True)

    op.add_column("users", sa.Column("institution_id", sa.Uuid(), nullable=True))
    op.add_column("users", sa.Column("student_roll", sa.String(length=60), nullable=True))
    op.add_column(
        "users", sa.Column("last_role_change_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index(op.f("ix_users_institution_id"), "users", ["institution_id"], unique=False)
    op.create_index(op.f("ix_users_student_roll"), "users", ["student_roll"], unique=False)
    _create_fk(
        op.f("fk_users_institution_id_institutions"),
        "users",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "memberships",
        sa.Column("institution_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Enum(
            "PLATFORM_OPERATOR", "INSTITUTION_ADMIN", "EXAM_CELL", "UPLOADER",
            "TEACHER", "CHIEF_EXAMINER", "AUDITOR", "STUDENT", "ADMIN", "EVALUATOR",
            name="userrole", native_enum=False, length=32,
        ), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["institution_id"], ["institutions.id"],
            name=op.f("fk_memberships_institution_id_institutions"), ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"],
            name=op.f("fk_memberships_user_id_users"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memberships")),
        sa.UniqueConstraint("institution_id", "user_id", name="uq_membership_institution_user"),
    )
    op.create_index(op.f("ix_memberships_institution_id"), "memberships", ["institution_id"])
    op.create_index(op.f("ix_memberships_user_id"), "memberships", ["user_id"])

    # --- exam additions, assignments and rubric versions ------------------ #
    op.add_column("exams", sa.Column("institution_id", sa.Uuid(), nullable=True))
    op.add_column("exams", sa.Column("semester", sa.String(length=40), nullable=True))
    op.add_column(
        "exams",
        sa.Column("rubric_status", _RUBRIC, nullable=False, server_default="DRAFT"),
    )
    op.add_column(
        "exams", sa.Column("rubric_version", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column("exams", sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("exams", sa.Column("locked_by_id", sa.Uuid(), nullable=True))
    op.add_column("exams", sa.Column("question_paper_storage_key", sa.String(length=600), nullable=True))
    op.add_column("exams", sa.Column("question_paper_filename", sa.String(length=400), nullable=True))
    op.add_column("exams", sa.Column("answer_key_storage_key", sa.String(length=600), nullable=True))
    op.add_column("exams", sa.Column("answer_key_filename", sa.String(length=400), nullable=True))
    op.add_column(
        "exams", sa.Column("processing_policy", _POLICY, nullable=False, server_default="CLOUD_FULL")
    )
    op.add_column(
        "exams", sa.Column("ai_enabled", sa.Boolean(), nullable=False, server_default=sa.true())
    )
    op.add_column(
        "exams",
        sa.Column("blind_first_default", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("exams", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(op.f("ix_exams_institution_id"), "exams", ["institution_id"])
    _create_fk(
        op.f("fk_exams_institution_id_institutions"),
        "exams", "institutions", ["institution_id"], ["id"], ondelete="SET NULL",
    )
    _create_fk(
        op.f("fk_exams_locked_by_id_users"),
        "exams", "users", ["locked_by_id"], ["id"], ondelete="SET NULL",
    )

    op.create_table(
        "exam_assignments",
        sa.Column("exam_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", _ASSIGNMENT, nullable=False),
        sa.Column("assigned_by_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["exam_id"], ["exams.id"], name=op.f("fk_exam_assignments_exam_id_exams"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_exam_assignments_user_id_users"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["assigned_by_id"], ["users.id"], name=op.f("fk_exam_assignments_assigned_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exam_assignments")),
        sa.UniqueConstraint("exam_id", "user_id", "role", name="uq_exam_assignment_role"),
    )
    op.create_index(op.f("ix_exam_assignments_exam_id"), "exam_assignments", ["exam_id"])
    op.create_index(op.f("ix_exam_assignments_user_id"), "exam_assignments", ["user_id"])

    op.create_table(
        "rubric_versions",
        sa.Column("exam_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", _RUBRIC, nullable=False, server_default="DRAFT"),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column("locked_by_id", sa.Uuid(), nullable=True),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["exam_id"], ["exams.id"], name=op.f("fk_rubric_versions_exam_id_exams"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_rubric_versions_created_by_id_users"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["locked_by_id"], ["users.id"], name=op.f("fk_rubric_versions_locked_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rubric_versions")),
        sa.UniqueConstraint("exam_id", "version", name="uq_rubric_version_exam_version"),
    )
    op.create_index(op.f("ix_rubric_versions_exam_id"), "rubric_versions", ["exam_id"])
    op.create_index(op.f("ix_rubric_versions_status"), "rubric_versions", ["status"])

    op.create_table(
        "exam_sessions",
        sa.Column("exam_id", sa.Uuid(), nullable=False),
        sa.Column("institution_id", sa.Uuid(), nullable=True),
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.Column("semester", sa.String(length=40), nullable=True),
        sa.Column("exam_date", sa.Date(), nullable=True),
        sa.Column("max_marks", sa.Numeric(precision=9, scale=2), nullable=True),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["exam_id"], ["exams.id"], name=op.f("fk_exam_sessions_exam_id_exams"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["institution_id"], ["institutions.id"], name=op.f("fk_exam_sessions_institution_id_institutions"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_exam_sessions_created_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exam_sessions")),
        sa.UniqueConstraint("exam_id", "label", name="uq_exam_session_label"),
    )
    op.create_index(op.f("ix_exam_sessions_exam_id"), "exam_sessions", ["exam_id"])
    op.create_index(op.f("ix_exam_sessions_institution_id"), "exam_sessions", ["institution_id"])

    # --- batches, scripts, jobs, events, exceptions ----------------------- #
    op.create_table(
        "exam_batches",
        sa.Column("institution_id", sa.Uuid(), nullable=True),
        sa.Column("exam_id", sa.Uuid(), nullable=False),
        sa.Column("rubric_version_id", sa.Uuid(), nullable=True),
        sa.Column("session_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("status", _BATCH, nullable=False, server_default="DRAFT"),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["institution_id"], ["institutions.id"], name=op.f("fk_exam_batches_institution_id_institutions"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["exam_id"], ["exams.id"], name=op.f("fk_exam_batches_exam_id_exams"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["rubric_version_id"], ["rubric_versions.id"], name=op.f("fk_exam_batches_rubric_version_id_rubric_versions"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["session_id"], ["exam_sessions.id"], name=op.f("fk_exam_batches_session_id_exam_sessions"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_exam_batches_created_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exam_batches")),
        sa.UniqueConstraint("idempotency_key", name="uq_exam_batch_idempotency_key"),
    )
    op.create_index(op.f("ix_exam_batches_institution_id"), "exam_batches", ["institution_id"])
    op.create_index(op.f("ix_exam_batches_exam_id"), "exam_batches", ["exam_id"])
    op.create_index(op.f("ix_exam_batches_status"), "exam_batches", ["status"])

    op.add_column("submissions", sa.Column("batch_id", sa.Uuid(), nullable=True))
    op.add_column("submissions", sa.Column("student_user_id", sa.Uuid(), nullable=True))
    op.add_column(
        "submissions",
        sa.Column("review_state", sa.String(length=20), nullable=False, server_default="not_started"),
    )
    op.create_index(op.f("ix_submissions_batch_id"), "submissions", ["batch_id"])
    op.create_index(op.f("ix_submissions_student_user_id"), "submissions", ["student_user_id"])
    _create_fk(
        op.f("fk_submissions_batch_id_exam_batches"),
        "submissions", "exam_batches", ["batch_id"], ["id"], ondelete="SET NULL",
    )
    _create_fk(
        op.f("fk_submissions_student_user_id_users"),
        "submissions", "users", ["student_user_id"], ["id"], ondelete="SET NULL",
    )

    op.create_table(
        "batch_scripts",
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("submission_id", sa.Uuid(), nullable=False),
        sa.Column("student_name", sa.String(length=200), nullable=True),
        sa.Column("student_roll", sa.String(length=60), nullable=True),
        sa.Column("original_filename", sa.String(length=400), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("missing_pages", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", _SCRIPT, nullable=False, server_default="DRAFT"),
        sa.Column("assigned_teacher_id", sa.Uuid(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["exam_batches.id"], name=op.f("fk_batch_scripts_batch_id_exam_batches"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["submission_id"], ["submissions.id"], name=op.f("fk_batch_scripts_submission_id_submissions"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["assigned_teacher_id"], ["users.id"], name=op.f("fk_batch_scripts_assigned_teacher_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_batch_scripts")),
        sa.UniqueConstraint("batch_id", "student_roll", name="uq_batch_script_student_roll"),
        sa.UniqueConstraint("submission_id", name="uq_batch_script_submission"),
    )
    op.create_index(op.f("ix_batch_scripts_batch_id"), "batch_scripts", ["batch_id"])
    op.create_index(op.f("ix_batch_scripts_submission_id"), "batch_scripts", ["submission_id"])
    op.create_index(op.f("ix_batch_scripts_status"), "batch_scripts", ["status"])
    op.create_index(op.f("ix_batch_scripts_assigned_teacher_id"), "batch_scripts", ["assigned_teacher_id"])
    op.create_index(op.f("ix_batch_scripts_sha256"), "batch_scripts", ["sha256"])

    op.add_column("processing_jobs", sa.Column("batch_id", sa.Uuid(), nullable=True))
    op.add_column("processing_jobs", sa.Column("batch_script_id", sa.Uuid(), nullable=True))
    op.create_index(op.f("ix_processing_jobs_batch_id"), "processing_jobs", ["batch_id"])
    op.create_index(op.f("ix_processing_jobs_batch_script_id"), "processing_jobs", ["batch_script_id"])
    _create_fk(
        op.f("fk_processing_jobs_batch_id_exam_batches"),
        "processing_jobs", "exam_batches", ["batch_id"], ["id"], ondelete="SET NULL",
    )
    _create_fk(
        op.f("fk_processing_jobs_batch_script_id_batch_scripts"),
        "processing_jobs", "batch_scripts", ["batch_script_id"], ["id"], ondelete="SET NULL",
    )

    op.create_table(
        "batch_jobs",
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("script_id", sa.Uuid(), nullable=True),
        sa.Column("stage", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("processing_job_id", sa.Uuid(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["exam_batches.id"], name=op.f("fk_batch_jobs_batch_id_exam_batches"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["script_id"], ["batch_scripts.id"], name=op.f("fk_batch_jobs_script_id_batch_scripts"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["processing_job_id"], ["processing_jobs.id"], name=op.f("fk_batch_jobs_processing_job_id_processing_jobs"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_batch_jobs")),
        sa.UniqueConstraint("idempotency_key", name="uq_batch_job_idempotency_key"),
    )
    op.create_index(op.f("ix_batch_jobs_batch_id"), "batch_jobs", ["batch_id"])
    op.create_index(op.f("ix_batch_jobs_script_id"), "batch_jobs", ["script_id"])

    op.create_table(
        "processing_events",
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("script_id", sa.Uuid(), nullable=True),
        sa.Column("stage", sa.String(length=40), nullable=False),
        sa.Column("from_status", sa.String(length=32), nullable=True),
        sa.Column("to_status", sa.String(length=32), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["exam_batches.id"], name=op.f("fk_processing_events_batch_id_exam_batches"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["script_id"], ["batch_scripts.id"], name=op.f("fk_processing_events_script_id_batch_scripts"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"], name=op.f("fk_processing_events_actor_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_processing_events")),
    )
    op.create_index(op.f("ix_processing_events_batch_id"), "processing_events", ["batch_id"])
    op.create_index(op.f("ix_processing_events_script_id"), "processing_events", ["script_id"])

    op.create_table(
        "exceptions",
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("script_id", sa.Uuid(), nullable=True),
        sa.Column("stage", sa.String(length=40), nullable=False),
        sa.Column("code", sa.String(length=60), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("severity", sa.String(length=20), nullable=False, server_default="error"),
        sa.Column("status", _EXCEPTION, nullable=False, server_default="OPEN"),
        sa.Column("resolved_by_id", sa.Uuid(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["exam_batches.id"], name=op.f("fk_exceptions_batch_id_exam_batches"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["script_id"], ["batch_scripts.id"], name=op.f("fk_exceptions_script_id_batch_scripts"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["resolved_by_id"], ["users.id"], name=op.f("fk_exceptions_resolved_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exceptions")),
    )
    op.create_index(op.f("ix_exceptions_batch_id"), "exceptions", ["batch_id"])
    op.create_index(op.f("ix_exceptions_script_id"), "exceptions", ["script_id"])
    op.create_index(op.f("ix_exceptions_status"), "exceptions", ["status"])

    # --- usage, budgets, teacher submissions ----------------------------- #
    op.create_table(
        "provider_usage",
        sa.Column("institution_id", sa.Uuid(), nullable=True),
        sa.Column("exam_id", sa.Uuid(), nullable=True),
        sa.Column("batch_id", sa.Uuid(), nullable=True),
        sa.Column("script_id", sa.Uuid(), nullable=True),
        sa.Column("page_id", sa.Uuid(), nullable=True),
        sa.Column("answer_id", sa.Uuid(), nullable=True),
        sa.Column("stage", sa.String(length=30), nullable=False),
        sa.Column("provider", sa.String(length=60), nullable=False),
        sa.Column("model", sa.String(length=160), nullable=False),
        sa.Column("prompt_version", sa.String(length=60), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("estimated_cost_usd", sa.Numeric(precision=12, scale=6), nullable=False, server_default="0"),
        sa.Column("output_hash", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="succeeded"),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["institution_id"], ["institutions.id"], name=op.f("fk_provider_usage_institution_id_institutions"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["exam_id"], ["exams.id"], name=op.f("fk_provider_usage_exam_id_exams"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["batch_id"], ["exam_batches.id"], name=op.f("fk_provider_usage_batch_id_exam_batches"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["script_id"], ["batch_scripts.id"], name=op.f("fk_provider_usage_script_id_batch_scripts"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["page_id"], ["submission_pages.id"], name=op.f("fk_provider_usage_page_id_submission_pages"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["answer_id"], ["answers.id"], name=op.f("fk_provider_usage_answer_id_answers"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_provider_usage")),
    )
    for col in ("institution_id", "exam_id", "batch_id", "script_id", "stage", "provider"):
        op.create_index(op.f(f"ix_provider_usage_{col}"), "provider_usage", [col])
    op.create_index("ix_provider_usage_created_at", "provider_usage", ["created_at"])
    op.create_index(
        "ix_provider_usage_exam_created", "provider_usage", ["exam_id", "created_at"]
    )
    op.create_index(
        "ix_provider_usage_batch_created", "provider_usage", ["batch_id", "created_at"]
    )

    op.create_table(
        "api_budgets",
        sa.Column("institution_id", sa.Uuid(), nullable=True),
        sa.Column("scope", sa.String(length=30), nullable=False),
        sa.Column("exam_id", sa.Uuid(), nullable=True),
        sa.Column("batch_id", sa.Uuid(), nullable=True),
        sa.Column("period", sa.String(length=20), nullable=False),
        sa.Column("limit_usd", sa.Numeric(precision=12, scale=6), nullable=False),
        sa.Column("spent_usd", sa.Numeric(precision=12, scale=6), nullable=False, server_default="0"),
        sa.Column("alert_ratio", sa.Float(), nullable=False, server_default="0.8"),
        sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_alert_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["institution_id"], ["institutions.id"], name=op.f("fk_api_budgets_institution_id_institutions"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["exam_id"], ["exams.id"], name=op.f("fk_api_budgets_exam_id_exams"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["batch_id"], ["exam_batches.id"], name=op.f("fk_api_budgets_batch_id_exam_batches"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_api_budgets")),
    )
    op.create_index(op.f("ix_api_budgets_scope"), "api_budgets", ["scope"])
    op.create_index(op.f("ix_api_budgets_exam_id"), "api_budgets", ["exam_id"])
    op.create_index(op.f("ix_api_budgets_batch_id"), "api_budgets", ["batch_id"])
    op.create_index(op.f("ix_api_budgets_institution_id"), "api_budgets", ["institution_id"])

    op.create_table(
        "teacher_submissions",
        sa.Column("script_id", sa.Uuid(), nullable=False),
        sa.Column("submission_id", sa.Uuid(), nullable=False),
        sa.Column("teacher_id", sa.Uuid(), nullable=False),
        sa.Column("status", _TEACHER_SUB, nullable=False, server_default="IN_PROGRESS"),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("total_score", sa.Numeric(precision=9, scale=2), nullable=True),
        sa.Column("note", sa.String(length=2000), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["script_id"], ["batch_scripts.id"], name=op.f("fk_teacher_submissions_script_id_batch_scripts"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["submission_id"], ["submissions.id"], name=op.f("fk_teacher_submissions_submission_id_submissions"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["teacher_id"], ["users.id"], name=op.f("fk_teacher_submissions_teacher_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_teacher_submissions")),
        sa.UniqueConstraint("script_id", "teacher_id", name="uq_teacher_submission_script_teacher"),
    )
    op.create_index(op.f("ix_teacher_submissions_script_id"), "teacher_submissions", ["script_id"])
    op.create_index(op.f("ix_teacher_submissions_submission_id"), "teacher_submissions", ["submission_id"])
    op.create_index(op.f("ix_teacher_submissions_teacher_id"), "teacher_submissions", ["teacher_id"])
    op.create_index(op.f("ix_teacher_submissions_status"), "teacher_submissions", ["status"])

    # --- publication ------------------------------------------------------ #
    op.create_table(
        "result_publications",
        sa.Column("exam_id", sa.Uuid(), nullable=False),
        sa.Column("institution_id", sa.Uuid(), nullable=True),
        sa.Column("status", _PUBLICATION, nullable=False, server_default="DRAFT"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("published_by_id", sa.Uuid(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reopened_by_id", sa.Uuid(), nullable=True),
        sa.Column("reopened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reopen_reason", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["exam_id"], ["exams.id"], name=op.f("fk_result_publications_exam_id_exams"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["institution_id"], ["institutions.id"], name=op.f("fk_result_publications_institution_id_institutions"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["published_by_id"], ["users.id"], name=op.f("fk_result_publications_published_by_id_users"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["reopened_by_id"], ["users.id"], name=op.f("fk_result_publications_reopened_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_result_publications")),
        sa.UniqueConstraint("exam_id", "version", name="uq_publication_exam_version"),
    )
    op.create_index(op.f("ix_result_publications_exam_id"), "result_publications", ["exam_id"])
    op.create_index(op.f("ix_result_publications_institution_id"), "result_publications", ["institution_id"])
    op.create_index(op.f("ix_result_publications_status"), "result_publications", ["status"])

    op.create_table(
        "published_results",
        sa.Column("publication_id", sa.Uuid(), nullable=False),
        sa.Column("submission_id", sa.Uuid(), nullable=False),
        sa.Column("student_user_id", sa.Uuid(), nullable=True),
        sa.Column("student_roll", sa.String(length=60), nullable=True),
        sa.Column("total_marks", sa.Numeric(precision=9, scale=2), nullable=False),
        sa.Column("max_marks", sa.Numeric(precision=9, scale=2), nullable=False),
        sa.Column("percentage", sa.Float(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["publication_id"], ["result_publications.id"], name=op.f("fk_published_results_publication_id_result_publications"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["submission_id"], ["submissions.id"], name=op.f("fk_published_results_submission_id_submissions"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["student_user_id"], ["users.id"], name=op.f("fk_published_results_student_user_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_published_results")),
        sa.UniqueConstraint("publication_id", "submission_id", name="uq_published_result_submission"),
    )
    op.create_index(op.f("ix_published_results_publication_id"), "published_results", ["publication_id"])
    op.create_index(op.f("ix_published_results_submission_id"), "published_results", ["submission_id"])
    op.create_index(op.f("ix_published_results_student_user_id"), "published_results", ["student_user_id"])
    op.create_index(op.f("ix_published_results_student_roll"), "published_results", ["student_roll"])

    op.create_table(
        "revaluation_requests",
        sa.Column("publication_id", sa.Uuid(), nullable=False),
        sa.Column("exam_id", sa.Uuid(), nullable=False),
        sa.Column("student_user_id", sa.Uuid(), nullable=False),
        sa.Column("student_roll", sa.String(length=60), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", _REVALUATION, nullable=False, server_default="REQUESTED"),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["publication_id"], ["result_publications.id"], name=op.f("fk_revaluation_requests_publication_id_result_publications"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["exam_id"], ["exams.id"], name=op.f("fk_revaluation_requests_exam_id_exams"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["student_user_id"], ["users.id"], name=op.f("fk_revaluation_requests_student_user_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_revaluation_requests")),
        sa.UniqueConstraint(
            "publication_id", "student_user_id", name="uq_revaluation_publication_student"
        ),
    )
    op.create_index(op.f("ix_revaluation_requests_publication_id"), "revaluation_requests", ["publication_id"])
    op.create_index(op.f("ix_revaluation_requests_exam_id"), "revaluation_requests", ["exam_id"])
    op.create_index(op.f("ix_revaluation_requests_student_user_id"), "revaluation_requests", ["student_user_id"])

    # --- audit and evaluation provenance ---------------------------------- #
    op.add_column("audit_logs", sa.Column("institution_id", sa.Uuid(), nullable=True))
    op.add_column("audit_logs", sa.Column("request_id", sa.String(length=64), nullable=True))
    _create_fk(
        op.f("fk_audit_logs_institution_id_institutions"),
        "audit_logs",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_audit_logs_institution_id"), "audit_logs", ["institution_id"])
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"])
    op.create_index(
        "ix_audit_logs_entity_created",
        "audit_logs",
        ["entity_type", "entity_id", "created_at"],
    )

    op.add_column("evaluations", sa.Column("rubric_version_id", sa.Uuid(), nullable=True))
    _create_fk(
        op.f("fk_evaluations_rubric_version_id_rubric_versions"),
        "evaluations",
        "rubric_versions",
        ["rubric_version_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_evaluations_rubric_version_id"), "evaluations", ["rubric_version_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_evaluations_rubric_version_id"), table_name="evaluations")
    op.drop_column("evaluations", "rubric_version_id")

    op.drop_index("ix_audit_logs_entity_created", table_name="audit_logs")
    op.drop_index("ix_audit_logs_created_at", table_name="audit_logs")
    op.drop_index(op.f("ix_audit_logs_institution_id"), table_name="audit_logs")
    op.drop_column("audit_logs", "request_id")
    op.drop_column("audit_logs", "institution_id")

    op.drop_table("revaluation_requests")
    op.drop_table("published_results")
    op.drop_table("result_publications")
    op.drop_table("teacher_submissions")
    op.drop_table("api_budgets")
    op.drop_table("provider_usage")
    op.drop_table("exceptions")
    op.drop_table("processing_events")
    op.drop_table("batch_jobs")

    op.drop_index(op.f("ix_processing_jobs_batch_script_id"), table_name="processing_jobs")
    op.drop_index(op.f("ix_processing_jobs_batch_id"), table_name="processing_jobs")
    _drop_fk(op.f("fk_processing_jobs_batch_script_id_batch_scripts"), "processing_jobs", type_="foreignkey")
    _drop_fk(op.f("fk_processing_jobs_batch_id_exam_batches"), "processing_jobs", type_="foreignkey")
    op.drop_column("processing_jobs", "batch_script_id")
    op.drop_column("processing_jobs", "batch_id")

    op.drop_table("batch_scripts")

    op.drop_index(op.f("ix_submissions_student_user_id"), table_name="submissions")
    op.drop_index(op.f("ix_submissions_batch_id"), table_name="submissions")
    _drop_fk(op.f("fk_submissions_student_user_id_users"), "submissions", type_="foreignkey")
    _drop_fk(op.f("fk_submissions_batch_id_exam_batches"), "submissions", type_="foreignkey")
    op.drop_column("submissions", "review_state")
    op.drop_column("submissions", "student_user_id")
    op.drop_column("submissions", "batch_id")

    op.drop_table("exam_batches")
    op.drop_table("exam_sessions")
    op.drop_table("rubric_versions")
    op.drop_table("exam_assignments")
    op.drop_table("memberships")

    op.drop_index(op.f("ix_exams_institution_id"), table_name="exams")
    for col in (
        "published_at", "blind_first_default", "ai_enabled", "processing_policy",
        "answer_key_filename", "answer_key_storage_key", "question_paper_filename",
        "question_paper_storage_key", "locked_by_id", "locked_at", "rubric_version",
        "rubric_status", "semester", "institution_id",
    ):
        op.drop_column("exams", col)

    op.drop_index(op.f("ix_users_student_roll"), table_name="users")
    op.drop_index(op.f("ix_users_institution_id"), table_name="users")
    _drop_fk(op.f("fk_users_institution_id_institutions"), "users", type_="foreignkey")
    op.drop_column("users", "last_role_change_at")
    op.drop_column("users", "student_roll")
    op.drop_column("users", "institution_id")

    op.drop_table("institutions")
