"""rubric extraction staging and source references

Additive revision. Extracted questions stay in ``rubric_extractions`` until the
exam cell explicitly applies the draft; no rubric is locked automatically.

Revision ID: b7c1e9a4d2f0
Revises: f4b7c2d91e60
Create Date: 2026-12-09 20:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b7c1e9a4d2f0"
down_revision: str | None = "f4b7c2d91e60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "rubric_extractions",
        sa.Column("exam_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "QUEUED",
                "EXTRACTING",
                "PARSING",
                "VALIDATING",
                "DRAFT_READY",
                "FAILED",
                "APPLIED",
                "DISCARDED",
                name="rubricextractionstatus",
                native_enum=False,
                length=20,
            ),
            nullable=False,
            server_default="QUEUED",
        ),
        sa.Column("source_document_ids", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("provider", sa.String(length=60), nullable=True),
        sa.Column("model", sa.String(length=160), nullable=True),
        sa.Column("prompt_version", sa.String(length=60), nullable=True),
        sa.Column("raw_response", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("parsed_json", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("warnings", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["exam_id"],
            ["exams.id"],
            name=op.f("fk_rubric_extractions_exam_id_exams"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_rubric_extractions_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rubric_extractions")),
    )
    op.create_index(op.f("ix_rubric_extractions_exam_id"), "rubric_extractions", ["exam_id"])
    op.create_index(op.f("ix_rubric_extractions_status"), "rubric_extractions", ["status"])

    op.add_column(
        "exams",
        sa.Column("selection_rules", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.add_column("questions", sa.Column("source_reference", sa.JSON(), nullable=True))
    op.add_column(
        "marking_criteria", sa.Column("source_reference", sa.JSON(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("marking_criteria", "source_reference")
    op.drop_column("questions", "source_reference")
    op.drop_column("exams", "selection_rules")
    op.drop_index(op.f("ix_rubric_extractions_status"), table_name="rubric_extractions")
    op.drop_index(op.f("ix_rubric_extractions_exam_id"), table_name="rubric_extractions")
    op.drop_table("rubric_extractions")
