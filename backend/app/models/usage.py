"""Provider usage ledger and budget caps.

One row per provider call is the source of truth for cost and latency. Token
counts are exact when a provider reports them and explicitly marked as
estimates otherwise. Budgets are checked before the next call; a cap is never
exceeded by "just one more" request.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class ProviderUsage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "provider_usage"
    __table_args__ = (
        Index("ix_provider_usage_created_at", "created_at"),
        Index("ix_provider_usage_exam_created", "exam_id", "created_at"),
        Index("ix_provider_usage_batch_created", "batch_id", "created_at"),
    )

    institution_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("institutions.id", ondelete="SET NULL"), index=True
    )
    exam_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exams.id", ondelete="SET NULL"), index=True
    )
    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exam_batches.id", ondelete="SET NULL"), index=True
    )
    script_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("batch_scripts.id", ondelete="SET NULL"), index=True
    )
    page_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("submission_pages.id", ondelete="SET NULL")
    )
    answer_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("answers.id", ondelete="SET NULL")
    )
    stage: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    model: Mapped[str] = mapped_column(String(160), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(60), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    estimated_cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 6), default=Decimal("0"), nullable=False
    )
    output_hash: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="succeeded", nullable=False)
    detail: Mapped[str | None] = mapped_column(Text)


class ApiBudget(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "api_budgets"

    institution_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE"), index=True
    )
    scope: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    exam_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exam_batches.id", ondelete="CASCADE"), index=True
    )
    period: Mapped[str] = mapped_column(String(20), nullable=False)
    limit_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    spent_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 6), default=Decimal("0"), nullable=False
    )
    alert_ratio: Mapped[float] = mapped_column(default=0.8, nullable=False)
    paused: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_alert_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
