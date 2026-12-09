"""Route modules."""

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

__all__ = [
    "auth",
    "admin",
    "exams",
    "extractions",
    "governance",
    "submissions",
    "batches",
    "answers",
    "reviews",
    "results",
    "publications",
    "providers",
    "system",
]
