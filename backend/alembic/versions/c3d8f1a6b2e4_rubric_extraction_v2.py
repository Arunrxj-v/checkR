"""rubric extraction v2: dedicated model and extraction mode

Additive revision. ``extraction_mode`` records whether the draft was produced
by the single-pass prompt or the two-pass long-paper fallback. Drafts still
live in ``rubric_extractions`` until an exam-cell user explicitly applies them.

Revision ID: c3d8f1a6b2e4
Revises: b7c1e9a4d2f0
Create Date: 2026-12-09 21:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c3d8f1a6b2e4"
down_revision: str | None = "b7c1e9a4d2f0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "rubric_extractions",
        sa.Column(
            "extraction_mode",
            sa.String(length=20),
            nullable=False,
            server_default="single_pass",
        ),
    )


def downgrade() -> None:
    op.drop_column("rubric_extractions", "extraction_mode")
