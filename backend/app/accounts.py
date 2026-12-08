from getpass import getpass

from argon2 import PasswordHasher

from .database import Session
from .models import memberships, organizations, users

passwords = PasswordHasher()


def create_account(email: str, password: str, org: str, role: str) -> None:
    email = email.strip().lower()
    with Session.begin() as db:
        org_id = db.execute(organizations.select().where(organizations.c.name == org)).scalar()
        if org_id is None:
            org_id = db.execute(organizations.insert().values(name=org).returning(organizations.c.id)).scalar_one()
        user_id = db.execute(users.insert().values(
            email=email, login_email=email, password_hash=passwords.hash(password),
        )
                             .returning(users.c.id)).scalar_one()
        db.execute(memberships.insert().values(organization_id=org_id, user_id=user_id, role=role))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Create a local DocuMind account")
    parser.add_argument("email")
    parser.add_argument("organization")
    parser.add_argument("--role", choices=["admin", "analyst", "reviewer", "viewer"], default="analyst")
    args = parser.parse_args()
    password = getpass("Password (at least 12 characters): ")
    if len(password) < 12:
        parser.error("Password must have at least 12 characters")
    create_account(args.email, password, args.organization, args.role)
