"""structured exception details

Additive revision. Stores machine-readable context for batch exceptions such
as requested_tokens/context_size for a context-window failure.

Revision ID: d4e9a2b7c1f3
Revises: c3d8f1a6b2e4
Create Date: 2026-12-10 17:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d4e9a2b7c1f3"
down_revision: str | None = "c3d8f1a6b2e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "exceptions",
        sa.Column(
            "details",
            sa.JSON(),
            nullable=False,
            server_default="{}",
        ),
    )


def downgrade() -> None:
    op.drop_column("exceptions", "details")
