"""Grant or revoke global platform dashboard access from a trusted shell."""

import argparse

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from .database import Session
from .models import platform_admins, users

PERSONAL_DOMAIN = "@personal.documind.invalid"


def account_id(db, identifier):
    value = identifier.strip().lower()
    candidates = [value]
    if "@" not in value:
        candidates.append(value + PERSONAL_DOMAIN)
    rows = db.execute(select(users.c.id).where(func.lower(users.c.email).in_(candidates))).scalars().all()
    if len(rows) != 1:
        raise ValueError("Account not found or ambiguous; use its login username or email.")
    return rows[0]


def grant(identifier):
    with Session.begin() as db:
        user_id = account_id(db, identifier)
        db.execute(insert(platform_admins).values(user_id=user_id).on_conflict_do_nothing(
            index_elements=[platform_admins.c.user_id],
        ))


def revoke(identifier):
    with Session.begin() as db:
        user_id = account_id(db, identifier)
        db.execute(delete(platform_admins).where(platform_admins.c.user_id == user_id))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Manage platform dashboard administrators")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("grant", "revoke"):
        command = commands.add_parser(action)
        command.add_argument("login", help="Existing account login email or public username")
    args = parser.parse_args()
    try:
        if args.action == "grant":
            grant(args.login)
        else:
            revoke(args.login)
    except ValueError as exc:
        parser.error(str(exc))
    verb = "granted" if args.action == "grant" else "revoked"
    print(f"Platform admin access {verb} for {args.login.strip().lower()}.")
