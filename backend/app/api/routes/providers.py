"""Operator-facing provider registry and cost controls (no exam content)."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import Field
from sqlalchemy import func, select

from app.api.deps import CurrentUser, DbSession, require_permissions
from app.core.config import settings
from app.db.enums import UserRole
from app.models.usage import ApiBudget, ProviderUsage
from app.schemas.common import ORMModel
from app.services import rbac_service
from app.services.rbac_service import Permission

router = APIRouter(prefix="/system", tags=["system-admin"])


class BudgetCreate(ORMModel):
    scope: str = Field(pattern="^(month|exam|batch)$")
    exam_id: uuid.UUID | None = None
    batch_id: uuid.UUID | None = None
    period: str = Field(min_length=1, max_length=20)
    limit_usd: float = Field(gt=0)
    alert_ratio: float = Field(default=0.8, ge=0, le=1)


class BudgetOut(ORMModel):
    id: uuid.UUID
    scope: str
    exam_id: uuid.UUID | None
    batch_id: uuid.UUID | None
    period: str
    limit_usd: float
    spent_usd: float
    alert_ratio: float
    paused: bool


def _operator_only(db, user: CurrentUser) -> None:
    roles = {user.role}
    if user.role not in {UserRole.PLATFORM_OPERATOR, UserRole.ADMIN}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform operator access only.",
        )
    del roles


@router.get("/providers")
async def providers(
    db: DbSession,
    user: CurrentUser,
    _: None = Depends(require_permissions(Permission.SYSTEM_ADMIN)),
) -> dict:
    _operator_only(db, user)
    kill = [
        item.strip()
        for item in (settings.ai_provider_kill_switch or "").split(",")
        if item.strip()
    ]
    return {
        "ocr": {
            "provider": settings.ai_ocr_provider or settings.ai_provider,
            "model": settings.ai_ocr_model
            or (
                settings.ocr_model
                if (settings.ai_ocr_provider or settings.ai_provider)
                in {"ollama", "local", "mock"}
                else settings.ai_model
            ),
        },
        "evaluation": {
            "provider": settings.ai_evaluation_provider or settings.ai_provider,
            "model": settings.ai_evaluation_model
            or (
                settings.evaluation_model
                if (settings.ai_evaluation_provider or settings.ai_provider)
                in {"ollama", "local", "mock"}
                else settings.ai_model
            ),
        },
        "kill_switch": kill,
        "budgets": {
            "monthly_usd": settings.ai_monthly_budget_usd,
            "exam_usd": settings.ai_exam_budget_usd,
            "batch_usd": settings.ai_batch_budget_usd,
            "alert_ratio": settings.ai_budget_alert_ratio,
        },
    }


@router.get("/usage")
async def usage(db: DbSession, user: CurrentUser) -> dict:
    roles, _ = await rbac_service.active_roles(db, user)
    if not (roles & {UserRole.PLATFORM_OPERATOR, UserRole.INSTITUTION_ADMIN, UserRole.ADMIN}):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform operator or institution administrator access only.",
        )
    now = dt.datetime.now(dt.UTC)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    conditions = [ProviderUsage.created_at >= month_start]
    if user.role != UserRole.PLATFORM_OPERATOR and user.institution_id is not None:
        conditions.append(ProviderUsage.institution_id == user.institution_id)
    total = (
        await db.execute(
            select(
                func.count(ProviderUsage.id),
                func.coalesce(func.sum(ProviderUsage.estimated_cost_usd), 0),
                func.coalesce(func.sum(ProviderUsage.input_tokens), 0),
                func.coalesce(func.sum(ProviderUsage.output_tokens), 0),
            ).where(*conditions)
        )
    ).one()
    return {
        "month": now.strftime("%Y-%m"),
        "institution_id": str(user.institution_id) if user.institution_id else None,
        "calls": int(total[0] or 0),
        "estimated_cost_usd": float(total[1] or 0),
        "input_tokens": int(total[2] or 0),
        "output_tokens": int(total[3] or 0),
    }


@router.get("/budgets", response_model=list[BudgetOut])
async def list_budgets(
    db: DbSession,
    user: CurrentUser,
    _: None = Depends(require_permissions(Permission.SYSTEM_ADMIN)),
) -> list[BudgetOut]:
    _operator_only(db, user)
    rows = (await db.execute(select(ApiBudget).order_by(ApiBudget.created_at.desc()))).scalars().all()
    return [
        BudgetOut(
            id=row.id,
            scope=row.scope,
            exam_id=row.exam_id,
            batch_id=row.batch_id,
            period=row.period,
            limit_usd=float(row.limit_usd),
            spent_usd=float(row.spent_usd),
            alert_ratio=row.alert_ratio,
            paused=row.paused,
        )
        for row in rows
    ]


@router.post("/budgets", response_model=BudgetOut, status_code=status.HTTP_201_CREATED)
async def create_budget(
    payload: BudgetCreate,
    db: DbSession,
    user: CurrentUser,
    _: None = Depends(require_permissions(Permission.SYSTEM_ADMIN)),
) -> BudgetOut:
    _operator_only(db, user)
    row = ApiBudget(
        scope=payload.scope,
        exam_id=payload.exam_id,
        batch_id=payload.batch_id,
        period=payload.period,
        limit_usd=Decimal(str(payload.limit_usd)),
        alert_ratio=payload.alert_ratio,
    )
    db.add(row)
    await db.flush()
    return BudgetOut(
        id=row.id,
        scope=row.scope,
        exam_id=row.exam_id,
        batch_id=row.batch_id,
        period=row.period,
        limit_usd=float(row.limit_usd),
        spent_usd=float(row.spent_usd),
        alert_ratio=row.alert_ratio,
        paused=row.paused,
    )
