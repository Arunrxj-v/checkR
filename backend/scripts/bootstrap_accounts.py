#!/usr/bin/env python3
"""Create/update the five local CheckR test accounts.

Passwords are read from ``backend/.env.test-accounts`` (gitignored) or from the
same environment variable names. The script never writes credentials into git.

    cd backend
    python scripts/bootstrap_accounts.py

Idempotent: existing emails are updated in place; no duplicate users are made.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import select  # noqa: E402

from app.core.security import hash_password  # noqa: E402
from app.db.enums import UserRole  # noqa: E402
from app.db.session import dispose_engine, get_sessionmaker  # noqa: E402
from app.models.institution import Membership  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services import institution_service  # noqa: E402

ACCOUNTS = (
    {
        "key": "ADMIN",
        "email": "admin@checkr.test",
        "full_name": "Institution Admin",
        "role": UserRole.ADMIN,
    },
    {
        "key": "EXAM_CELL",
        "email": "examcell@checkr.test",
        "full_name": "Exam Cell",
        "role": UserRole.EXAM_CELL,
    },
    {
        "key": "UPLOADER",
        "email": "uploader@checkr.test",
        "full_name": "Uploader",
        "role": UserRole.UPLOADER,
    },
    {
        "key": "TEACHER",
        "email": "teacher@checkr.test",
        "full_name": "Teacher",
        "role": UserRole.TEACHER,
    },
    {
        "key": "STUDENT",
        "email": "student@checkr.test",
        "full_name": "Student",
        "role": UserRole.STUDENT,
    },
)

CREDENTIALS_FILE = BACKEND_ROOT / ".env.test-accounts"


def _load_credentials() -> dict[str, str]:
    values: dict[str, str] = {}
    if CREDENTIALS_FILE.exists():
        for line in CREDENTIALS_FILE.read_text().splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, value = stripped.split("=", 1)
            values[key.strip()] = value.strip()
    for account in ACCOUNTS:
        key = f"CHECKR_{account['key']}_PASSWORD"
        values.setdefault(key, os.environ.get(key, ""))
    missing = [
        f"CHECKR_{account['key']}_PASSWORD"
        for account in ACCOUNTS
        if not values.get(f"CHECKR_{account['key']}_PASSWORD")
    ]
    if missing:
        raise SystemExit(
            "Missing credentials: "
            + ", ".join(missing)
            + f". Put them in {CREDENTIALS_FILE} or the environment."
        )
    return values


async def main() -> None:
    credentials = _load_credentials()
    maker = get_sessionmaker()
    try:
        async with maker() as db:
            institution = await institution_service.get_or_create_default(db)
            printed: list[tuple[str, str, str]] = []
            for account in ACCOUNTS:
                email = account["email"].lower()
                password = credentials[f"CHECKR_{account['key']}_PASSWORD"]
                user = (
                    await db.execute(select(User).where(User.email == email))
                ).scalar_one_or_none()
                if user is None:
                    user = User(
                        email=email,
                        full_name=account["full_name"],
                        hashed_password=hash_password(password),
                        role=account["role"],
                        department="Computer Science",
                        institution=institution.name,
                        institution_id=institution.id,
                        is_active=True,
                    )
                    db.add(user)
                    await db.flush()
                else:
                    user.full_name = account["full_name"]
                    user.hashed_password = hash_password(password)
                    user.role = account["role"]
                    user.department = "Computer Science"
                    user.institution = institution.name
                    user.institution_id = institution.id
                    user.is_active = True
                    await db.flush()

                membership = (
                    await db.execute(
                        select(Membership).where(Membership.user_id == user.id)
                    )
                ).scalar_one_or_none()
                if membership is None:
                    db.add(
                        Membership(
                            institution_id=institution.id,
                            user_id=user.id,
                            role=account["role"],
                            is_active=True,
                        )
                    )
                else:
                    membership.institution_id = institution.id
                    membership.role = account["role"]
                    membership.is_active = True
                await db.flush()
                printed.append((account["role"].value, email, password))

            await db.commit()
            print("\nCheckR test accounts (local only)\n")
            print(f"{'Role':<18} {'Email':<28} {'Password'}")
            print(f"{'-' * 18} {'-' * 28} {'-' * 24}")
            for role, email, password in printed:
                print(f"{role:<18} {email:<28} {password}")
            print(
                "\nInstitution: "
                f"{institution.name} ({institution.slug})"
            )
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
