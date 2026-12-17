"""Provider policy, usage ledger and budget caps.

Budgets are checked *before* a provider call and recorded after it succeeds.
If a cap or kill switch blocks the call, the caller receives an
``AIProviderError`` so the script goes to the exception queue instead of
silently spending more.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.base import AIProviderError
from app.core.config import settings
from app.db.enums import ProcessingPolicy
from app.models.exam import Exam
from app.models.usage import ApiBudget, ProviderUsage


def _kill_switched(provider: str) -> bool:
    names = {
        item.strip().lower()
        for item in (settings.ai_provider_kill_switch or "").split(",")
        if item.strip()
    }
    return provider.lower() in names


def assert_provider_allowed(exam: Exam | None, provider: str) -> None:
    if _kill_switched(provider):
        raise AIProviderError(
            f"Provider '{provider}' is disabled by the operator kill switch.",
            retryable=False,
            kind="config",
        )
    if exam is None:
        return
    if not exam.ai_enabled:
        raise AIProviderError(
            "AI processing is disabled for this examination.",
            retryable=False,
            kind="config",
        )
    policy = exam.processing_policy or ProcessingPolicy.CLOUD_FULL
    if policy == ProcessingPolicy.LOCAL_ONLY and provider.lower() not in {
        "ollama",
        "local",
        "mock",
    }:
        raise AIProviderError(
            "This examination is local-only; a cloud provider was refused.",
            retryable=False,
            kind="config",
        )


async def assert_budget(
    db: AsyncSession,
    *,
    exam_id: uuid.UUID | None,
    batch_id: uuid.UUID | None,
) -> None:
    now = dt.datetime.now(dt.UTC)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    async def spent(where) -> Decimal:
        return (
            await db.execute(
                select(func.coalesce(func.sum(ProviderUsage.estimated_cost_usd), 0)).where(
                    where
                )
            )
        ).scalar_one() or Decimal("0")

    # Configured hard caps.
    if settings.ai_monthly_budget_usd > 0:
        total = await spent(ProviderUsage.created_at >= month_start)
        if total >= Decimal(str(settings.ai_monthly_budget_usd)):
            raise AIProviderError(
                "The monthly AI budget cap has been reached; no further calls were made.",
                retryable=False,
                kind="config",
            )
    if exam_id and settings.ai_exam_budget_usd > 0:
        total = await spent(ProviderUsage.exam_id == exam_id)
        if total >= Decimal(str(settings.ai_exam_budget_usd)):
            raise AIProviderError(
                "The examination AI budget cap has been reached; no further calls were made.",
                retryable=False,
                kind="config",
            )
    if batch_id and settings.ai_batch_budget_usd > 0:
        total = await spent(ProviderUsage.batch_id == batch_id)
        if total >= Decimal(str(settings.ai_batch_budget_usd)):
            raise AIProviderError(
                "The batch AI budget cap has been reached; no further calls were made.",
                retryable=False,
                kind="config",
            )

    # Operator-created budget rows (scope=month/exam/batch).
    conditions = []
    if exam_id:
        conditions.append((ApiBudget.scope == "exam") & (ApiBudget.exam_id == exam_id))
    if batch_id:
        conditions.append((ApiBudget.scope == "batch") & (ApiBudget.batch_id == batch_id))
    conditions.append(
        (ApiBudget.scope == "month")
        & (ApiBudget.period == now.strftime("%Y-%m"))
    )
    if conditions:
        rows = (
            await db.execute(
                select(ApiBudget).where(
                    ApiBudget.limit_usd > 0,
                    or_(*conditions),
                )
            )
        ).scalars().all()
        for row in rows:
            if row.paused:
                raise AIProviderError(
                    f"The {row.scope} AI budget is paused by the operator; no further calls were made.",
                    retryable=False,
                    kind="config",
                )
            if Decimal(row.spent_usd) >= Decimal(row.limit_usd):
                raise AIProviderError(
                    f"The {row.scope} AI budget cap has been reached; no further calls were made.",
                    retryable=False,
                    kind="config",
                )


def _tokens(text: str | None) -> int:
    if not text:
        return 0
    return max(1, len(text) // 4)


def _cost(input_tokens: int, output_tokens: int) -> Decimal:
    per_in = Decimal(str(settings.ai_input_cost_per_million_usd)) / Decimal(1000000)
    per_out = Decimal(str(settings.ai_output_cost_per_million_usd)) / Decimal(1000000)
    return (Decimal(input_tokens) * per_in + Decimal(output_tokens) * per_out).quantize(
        Decimal("0.000001")
    )


async def record_usage(
    db: AsyncSession,
    *,
    stage: str,
    provider: str,
    model: str,
    prompt_version: str,
    exam_id: uuid.UUID | None,
    batch_id: uuid.UUID | None = None,
    script_id: uuid.UUID | None = None,
    page_id: uuid.UUID | None = None,
    answer_id: uuid.UUID | None = None,
    input_text: str | None = None,
    output_text: str | None = None,
    latency_ms: int | None = None,
    status: str = "succeeded",
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
) -> ProviderUsage:
    # Exact provider-reported counts win over the character-based estimate.
    input_tokens = (
        int(prompt_tokens) if prompt_tokens is not None else _tokens(input_text)
    )
    output_tokens = (
        int(completion_tokens)
        if completion_tokens is not None
        else _tokens(output_text)
    )
    estimated = _cost(input_tokens, output_tokens)
    usage = ProviderUsage(
        institution_id=None,
        exam_id=exam_id,
        batch_id=batch_id,
        script_id=script_id,
        page_id=page_id,
        answer_id=answer_id,
        stage=stage,
        provider=provider,
        model=model,
        prompt_version=prompt_version,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        latency_ms=latency_ms,
        estimated_cost_usd=estimated,
        output_hash=hashlib.sha256((output_text or "").encode("utf-8")).hexdigest(),
        status=status,
    )
    if exam_id:
        exam = await db.get(Exam, exam_id)
        if exam is not None:
            usage.institution_id = exam.institution_id
    db.add(usage)

    # Keep operator budget rows in sync. They are advisory ledgers; the hard
    # stop above is authoritative even if no row exists.
    now = dt.datetime.now(dt.UTC)
    rows = (
        await db.execute(
            select(ApiBudget).where(
                ApiBudget.paused.is_(False),
                ApiBudget.limit_usd > 0,
            )
        )
    ).scalars().all()
    for row in rows:
        if row.scope == "exam" and row.exam_id == exam_id:
            row.spent_usd = Decimal(row.spent_usd) + estimated
        elif row.scope == "batch" and row.batch_id == batch_id:
            row.spent_usd = Decimal(row.spent_usd) + estimated
        elif row.scope == "month" and row.period == now.strftime("%Y-%m"):
            row.spent_usd = Decimal(row.spent_usd) + estimated
    await db.flush()
    return usage
