"""Persist line correction targets and goods receipt snapshots."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("field_corrections", sa.Column("line_key", sa.String(64)))
    op.add_column("matching_results", sa.Column("goods_receipt", JSONB))


def downgrade():
    op.drop_column("matching_results", "goods_receipt")
    op.drop_column("field_corrections", "line_key")
