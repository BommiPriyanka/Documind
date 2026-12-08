"""Revoke sessions created before email-code sign-in was enforced."""

from alembic import op


revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("DELETE FROM sessions")


def downgrade():
    pass
