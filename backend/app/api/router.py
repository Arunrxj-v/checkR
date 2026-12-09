"""API routers, aggregated under the configured prefix."""

from fastapi import APIRouter

from app.api.routes import (
    admin,
    answers,
    auth,
    batches,
    exams,
    extractions,
    governance,
    providers,
    publications,
    results,
    reviews,
    submissions,
    system,
)

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(admin.router)
api_router.include_router(exams.router)
api_router.include_router(governance.router)
api_router.include_router(extractions.router)
api_router.include_router(submissions.router)
api_router.include_router(batches.router)
api_router.include_router(answers.router)
api_router.include_router(reviews.router)
api_router.include_router(results.router)
api_router.include_router(providers.router)
api_router.include_router(publications.router)
api_router.include_router(system.router)

__all__ = ["api_router"]
