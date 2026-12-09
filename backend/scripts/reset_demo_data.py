#!/usr/bin/env python3
"""Remove demo/mock examination data and the old demo account.

This is an explicit operator action. It requires ``--yes``, refuses to run in
production, prints before/after row counts, and is safe to run twice. It never
drops tables or the Alembic version table.

Run from the backend directory (or inside the backend container):

    python scripts/reset_demo_data.py --yes
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import text  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.db.session import dispose_engine, get_sessionmaker  # noqa: E402

#: Known legacy demo accounts. Real accounts are never deleted by this script.
DEMO_EMAILS = ("teacher@checkr.edu",)

#: Data tables in FK-safe delete order. The five role accounts and institutions
#: are intentionally not deleted.
DATA_TABLES = (
    "revaluation_requests",
    "published_results",
    "result_publications",
    "teacher_submissions",
    "provider_usage",
    "exceptions",
    "processing_events",
    "batch_jobs",
    "processing_jobs",
    "batch_scripts",
    "exam_batches",
    "exam_assignments",
    "rubric_versions",
    "exam_sessions",
    "evaluation_criteria",
    "teacher_reviews",
    "evaluations",
    "answer_regions",
    "ocr_results",
    "answers",
    "submission_pages",
    "submissions",
    "marking_criteria",
    "questions",
    "exams",
)

#: Everything printed before/after, including tables we preserve.
COUNT_TABLES = DATA_TABLES + (
    "institutions",
    "memberships",
    "api_budgets",
    "users",
    "audit_logs",
)


async def _count(db, table: str) -> int:
    return int((await db.execute(text(f'SELECT count(*) FROM "{table}"'))).scalar_one())


async def _delete(db, statement: str, **params) -> int:
    result = await db.execute(text(statement), params)
    return int(result.rowcount or 0)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yes", action="store_true", help="Confirm the data reset.")
    args = parser.parse_args()
    if not args.yes:
        print("Refusing to delete data without --yes.")
        raise SystemExit(2)
    if settings.is_production:
        print("Refusing to run with ENVIRONMENT=production.")
        raise SystemExit(3)

    maker = get_sessionmaker()
    try:
        async with maker() as db:
            email_placeholders = ", ".join(
                f":e{i}" for i in range(len(DEMO_EMAILS))
            )
            email_params = {
                f"e{i}": email for i, email in enumerate(DEMO_EMAILS)
            }
            demo_ids = [
                row[0]
                for row in (
                    await db.execute(
                        text(
                            "SELECT id FROM users WHERE email IN "
                            f"({email_placeholders})"
                        ),
                        email_params,
                    )
                ).all()
            ]

            print("BEFORE")
            before = {table: await _count(db, table) for table in COUNT_TABLES}
            for table in COUNT_TABLES:
                print(f"  {table:24} {before[table]:6}")

            for table in DATA_TABLES:
                deleted = await _delete(db, f'DELETE FROM "{table}"')
                print(f"  deleted {deleted:6} from {table}")

            if demo_ids:
                placeholders = ", ".join(f":id{i}" for i in range(len(demo_ids)))
                params = {f"id{i}": value for i, value in enumerate(demo_ids)}
                deleted_audit = await _delete(
                    db,
                    f"DELETE FROM audit_logs WHERE actor_id IN ({placeholders}) "
                    "OR actor_email IN (:email0) "
                    "OR lower(coalesce(description, '')) LIKE '%mock%' "
                    "OR lower(coalesce(description, '')) LIKE '%seed%'",
                    **params,
                    email0=DEMO_EMAILS[0],
                )
                deleted_tokens = await _delete(
                    db,
                    f"DELETE FROM refresh_tokens WHERE user_id IN ({placeholders})",
                    **params,
                )
                deleted_memberships = await _delete(
                    db,
                    f"DELETE FROM memberships WHERE user_id IN ({placeholders})",
                    **params,
                )
                deleted_users = await _delete(
                    db,
                    f"DELETE FROM users WHERE id IN ({placeholders})",
                    **params,
                )
                print(
                    "  removed demo account rows: "
                    f"audit={deleted_audit} tokens={deleted_tokens} "
                    f"memberships={deleted_memberships} users={deleted_users}"
                )
            else:
                deleted_audit = await _delete(
                    db,
                    "DELETE FROM audit_logs "
                    "WHERE lower(coalesce(description, '')) LIKE '%mock%' "
                    "OR lower(coalesce(description, '')) LIKE '%seed%'",
                )
                print(
                    "  no legacy demo account found; "
                    f"removed {deleted_audit} mock/seed audit rows"
                )

            await db.commit()

            print("AFTER")
            for table in COUNT_TABLES:
                print(f"  {table:24} {await _count(db, table):6}")
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
