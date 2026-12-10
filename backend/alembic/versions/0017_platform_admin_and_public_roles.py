"""Add platform administration and consolidate workspace roles."""

import sqlalchemy as sa
from alembic import op


revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "users",
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.alter_column("users", "created_at", server_default=sa.func.now())
    op.create_index("ix_users_created_at", "users", ["created_at"])

    op.add_column("document_versions", sa.Column("uploader_id", sa.BigInteger(), nullable=True))
    op.execute(
        "UPDATE document_versions AS version SET uploader_id = document.uploader_id "
        "FROM documents AS document WHERE document.id = version.document_id"
    )
    op.alter_column("document_versions", "uploader_id", nullable=False)
    op.create_foreign_key(
        "document_version_uploader_membership", "document_versions", "memberships",
        ["organization_id", "uploader_id"], ["organization_id", "user_id"],
    )
    op.create_index("ix_document_versions_uploader_id", "document_versions", ["uploader_id"])

    op.create_table(
        "platform_admins",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_index("ix_documents_uploader_id", "documents", ["uploader_id"])
    op.create_index("ix_field_corrections_actor_id", "field_corrections", ["actor_id"])

    op.create_table(
        "membership_role_backup_0017",
        sa.Column("organization_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("organization_id", "user_id"),
    )
    op.execute(
        "INSERT INTO membership_role_backup_0017 "
        "SELECT organization_id, user_id, role FROM memberships "
        "WHERE role IN ('analyst', 'reviewer', 'viewer')"
    )
    op.create_table(
        "invitation_role_backup_0017",
        sa.Column("invitation_id", sa.BigInteger(), primary_key=True),
        sa.Column("role", sa.Text(), nullable=False),
    )
    op.execute(
        "INSERT INTO invitation_role_backup_0017 "
        "SELECT id, role FROM workspace_invitations "
        "WHERE role IN ('analyst', 'reviewer', 'viewer')"
    )

    op.drop_constraint("membership_role", "memberships", type_="check")
    op.execute(
        "UPDATE memberships SET role = 'public' "
        "WHERE role IN ('analyst', 'reviewer', 'viewer')"
    )
    op.create_check_constraint("membership_role", "memberships", "role IN ('admin', 'public')")

    op.drop_constraint("invitation_role", "workspace_invitations", type_="check")
    op.execute(
        "UPDATE workspace_invitations SET role = 'public' "
        "WHERE role IN ('analyst', 'reviewer', 'viewer')"
    )
    op.create_check_constraint("invitation_role", "workspace_invitations", "role IN ('admin', 'public')")


def downgrade():
    op.drop_constraint("invitation_role", "workspace_invitations", type_="check")
    op.execute("UPDATE workspace_invitations SET role = 'analyst' WHERE role = 'public'")
    op.execute(
        "UPDATE workspace_invitations AS invitation SET role = backup.role "
        "FROM invitation_role_backup_0017 AS backup "
        "WHERE invitation.id = backup.invitation_id AND invitation.role = 'analyst'"
    )
    op.create_check_constraint(
        "invitation_role", "workspace_invitations",
        "role IN ('admin', 'analyst', 'reviewer', 'viewer')",
    )

    op.drop_constraint("membership_role", "memberships", type_="check")
    op.execute("UPDATE memberships SET role = 'analyst' WHERE role = 'public'")
    op.execute(
        "UPDATE memberships AS membership SET role = backup.role "
        "FROM membership_role_backup_0017 AS backup "
        "WHERE membership.organization_id = backup.organization_id "
        "AND membership.user_id = backup.user_id AND membership.role = 'analyst'"
    )
    op.create_check_constraint(
        "membership_role", "memberships",
        "role IN ('admin', 'analyst', 'reviewer', 'viewer')",
    )

    op.drop_table("invitation_role_backup_0017")
    op.drop_table("membership_role_backup_0017")
    op.drop_index("ix_field_corrections_actor_id", table_name="field_corrections")
    op.drop_index("ix_documents_uploader_id", table_name="documents")
    op.drop_table("platform_admins")
    op.drop_index("ix_document_versions_uploader_id", table_name="document_versions")
    op.drop_constraint(
        "document_version_uploader_membership", "document_versions", type_="foreignkey",
    )
    op.drop_column("document_versions", "uploader_id")
    op.drop_index("ix_users_created_at", table_name="users")
    op.drop_column("users", "created_at")
