"""Require a one-time email code for each sign-in."""

import sqlalchemy as sa
from alembic import op


revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("login_email", sa.Text(), nullable=True))
    op.execute(
        "UPDATE users SET login_email = lower(email) "
        "WHERE email NOT LIKE '%@personal.documind.invalid'"
    )
    op.create_index(
        "uq_users_login_email_lower", "users", [sa.text("lower(login_email)")],
        unique=True, postgresql_where=sa.text("login_email IS NOT NULL"),
    )
    op.create_table(
        "login_challenges",
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("pending_email", sa.Text()),
        sa.Column("code_hash", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "purpose IN ('login', 'enroll_pending', 'enroll_code')",
            name="login_challenge_purpose",
        ),
        sa.CheckConstraint("attempts BETWEEN 0 AND 5", name="login_challenge_attempts"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("token_hash"),
    )
    op.create_index("ix_login_challenges_expires_at", "login_challenges", ["expires_at"])


def downgrade():
    op.drop_index("ix_login_challenges_expires_at", table_name="login_challenges")
    op.drop_table("login_challenges")
    op.drop_index("uq_users_login_email_lower", table_name="users")
    op.drop_column("users", "login_email")
