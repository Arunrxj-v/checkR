"""Teacher review queue and explicit review submission."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import CurrentUser, DbSession, MarksSubmission, require_permissions
from app.schemas.review import ReviewQueueItem, ReviewSubmitOut, ReviewSubmitRequest
from app.services import review_service
from app.services.rbac_service import Permission
from app.services.review_service import ReviewError

router = APIRouter(tags=["reviews"])


@router.get("/reviews/queue", response_model=list[ReviewQueueItem])
async def review_queue(
    db: DbSession,
    user: CurrentUser,
    _: None = Depends(require_permissions(Permission.REVIEW)),
) -> list[ReviewQueueItem]:
    rows = await review_service.review_queue(db, user=user)
    return [ReviewQueueItem.model_validate(row) for row in rows]


@router.post("/submissions/{submission_id}/review/submit", response_model=ReviewSubmitOut)
async def submit_review(
    payload: ReviewSubmitRequest,
    submission: MarksSubmission,
    db: DbSession,
    user: CurrentUser,
) -> ReviewSubmitOut:
    await require_permissions(Permission.REVIEW_SUBMIT)(user=user, db=db)
    try:
        result = await review_service.submit_review(
            db, submission=submission, actor=user, note=payload.note
        )
    except ReviewError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return ReviewSubmitOut.model_validate(result)
