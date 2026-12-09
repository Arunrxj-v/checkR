"""One-off production bootstrap for the first institution administrator.

Run once, from the backend container, with a password supplied through the
environment or a prompt (never a shell history argument in production):

    CHECKR_BOOTSTRAP_PASSWORD='...' python -m app.db.bootstrap \
        --email controller@university.edu \
        --full-name 'Controller of Examinations' \
        --institution 'University of Example' \
        --slug university-of-example

The command refuses to overwrite an existing account or institution.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys

from sqlalchemy import select

from app.core.security import hash_password, password_problems
from app.db.enums import UserRole
from app.db.session import dispose_engine, get_sessionmaker
from app.models.institution import Institution, Membership
from app.models.user import User


async def bootstrap(
    *, email: str, password: str, full_name: str, institution_name: str, slug: str
) -> None:
    problems = password_problems(password)
    if problems:
        raise SystemExit(" ".join(problems))

    try:
        async with get_sessionmaker()() as db:
            existing = (
                await db.execute(select(User).where(User.email == email.lower().strip()))
            ).scalar_one_or_none()
            if existing is not None:
                raise SystemExit("An account with that email already exists.")
            institution = (
                await db.execute(select(Institution).where(Institution.slug == slug))
            ).scalar_one_or_none()
            if institution is None:
                institution = Institution(name=institution_name, slug=slug, is_active=True)
                db.add(institution)
                await db.flush()
            user = User(
                email=email.lower().strip(),
                full_name=full_name.strip(),
                hashed_password=hash_password(password),
                role=UserRole.INSTITUTION_ADMIN,
                institution=institution.name,
                institution_id=institution.id,
                is_active=True,
            )
            db.add(user)
            await db.flush()
            db.add(
                Membership(
                    institution_id=institution.id,
                    user_id=user.id,
                    role=UserRole.INSTITUTION_ADMIN,
                    is_active=True,
                )
            )
            await db.commit()
            print(f"Provisioned institution administrator {user.email} in {institution.name}.")
    finally:
        await dispose_engine()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--full-name", required=True)
    parser.add_argument("--institution", required=True)
    parser.add_argument("--slug", required=True)
    parser.add_argument(
        "--password-env",
        default="CHECKR_BOOTSTRAP_PASSWORD",
        help="Environment variable holding the password (default: CHECKR_BOOTSTRAP_PASSWORD).",
    )
    args = parser.parse_args()
    password = os.environ.get(args.password_env) or getpass.getpass("Password: ")
    if not password:
        sys.exit("A password is required.")
    asyncio.run(
        bootstrap(
            email=args.email,
            password=password,
            full_name=args.full_name,
            institution_name=args.institution,
            slug=args.slug,
        )
    )


if __name__ == "__main__":
    main()
