from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, Computed, DateTime, ForeignKey, ForeignKeyConstraint,
    Date, Identity, Index, Integer, MetaData, Numeric, String, Table, Text, UniqueConstraint, false, func,
)

from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR

metadata = MetaData()


def key():
    return Column("id", BigInteger, Identity(), primary_key=True)


def created():
    return Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False)


organizations = Table(
    "organizations", metadata, key(), Column("name", Text, unique=True, nullable=False),
    Column("personal", Boolean, nullable=False, server_default=false()),
)
users = Table("users", metadata, key(), Column("email", Text, unique=True, nullable=False),
              Column("password_hash", Text, nullable=False), Column("login_email", Text),
              Column("created_at", DateTime(timezone=True), nullable=True, server_default=func.now()))
Index("ix_users_created_at", users.c.created_at)
Index("uq_users_login_email_lower", func.lower(users.c.login_email), unique=True,
      postgresql_where=users.c.login_email.is_not(None))
platform_admins = Table(
    "platform_admins", metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    created(),
)
memberships = Table(
    "memberships", metadata,
    Column("organization_id", ForeignKey("organizations.id"), primary_key=True),
    Column("user_id", ForeignKey("users.id"), primary_key=True),
    Column("role", Text, nullable=False),
    CheckConstraint("role IN ('admin', 'public')", name="membership_role"),
)
sessions = Table(
    "sessions", metadata, Column("token_hash", String(64), primary_key=True),
    Column("organization_id", BigInteger, nullable=False),
    Column("user_id", BigInteger, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False, index=True),
    ForeignKeyConstraint(["organization_id", "user_id"],
                         ["memberships.organization_id", "memberships.user_id"], ondelete="CASCADE"),
)
documents = Table(
    "documents", metadata, key(), Column("organization_id", ForeignKey("organizations.id"), nullable=False),
    Column("uploader_id", BigInteger, nullable=False),
    Column("kind", Text, nullable=False), created(),
    CheckConstraint("kind IN ('invoice', 'purchase_order')", name="document_kind"),
    UniqueConstraint("id", "organization_id"),
    ForeignKeyConstraint(["organization_id", "uploader_id"],
                         ["memberships.organization_id", "memberships.user_id"]),
)
Index("ix_documents_uploader_id", documents.c.uploader_id)
versions = Table(
    "document_versions", metadata, key(), Column("document_id", BigInteger, nullable=False),
    Column("organization_id", BigInteger, nullable=False), Column("uploader_id", BigInteger, nullable=False),
    Column("version", Integer, nullable=False), Column("filename", Text, nullable=False),
    Column("storage_key", Text, unique=True, nullable=False), Column("sha256", String(64), nullable=False),
    Column("size_bytes", BigInteger, nullable=False), Column("page_count", Integer, nullable=False), created(),
    ForeignKeyConstraint(["document_id", "organization_id"], ["documents.id", "documents.organization_id"]),
    ForeignKeyConstraint(["organization_id", "uploader_id"],
                         ["memberships.organization_id", "memberships.user_id"],
                         name="document_version_uploader_membership"),
    UniqueConstraint("document_id", "version"), UniqueConstraint("organization_id", "sha256"),
    UniqueConstraint("id", "organization_id", name="document_version_tenant"),
)
Index("ix_document_versions_uploader_id", versions.c.uploader_id)
pages = Table(
    "document_pages", metadata, Column("version_id", ForeignKey("document_versions.id"), primary_key=True),
    Column("page_number", Integer, primary_key=True), Column("text", Text, nullable=False),
    Column("method", Text, nullable=False), Column("warning", Text),
)
jobs = Table(
    "processing_jobs", metadata, Column("version_id", ForeignKey("document_versions.id"), primary_key=True),
    Column("status", Text, nullable=False, index=True), Column("attempts", Integer, nullable=False),
    Column("error", Text), created(),
    CheckConstraint("status IN ('queued', 'processing', 'ready', 'partial', 'failed')", name="job_status"),
)

extractions = Table(
    "document_extractions", metadata,
    Column("version_id", ForeignKey("document_versions.id"), primary_key=True),
    Column("document_number", Text), Column("issue_date", Date),
    Column("due_date", Date), Column("delivery_date", Date), Column("po_reference", Text),
    Column("vendor", Text), Column("buyer", Text), Column("vendor_tax_id", Text),
    Column("buyer_tax_id", Text), Column("payment_terms", Text), Column("currency", String(3)),
    Column("subtotal", Numeric(20, 4)), Column("discount", Numeric(20, 4)),
    Column("tax", Numeric(20, 4)), Column("shipping", Numeric(20, 4)),
    Column("printed_total", Numeric(20, 4)), Column("calculated_total", Numeric(20, 4)),
    Column("validation_warning", Text),
    Column("assistance_status", Text),
)
line_items = Table(
    "extraction_line_items", metadata,
    Column("version_id", ForeignKey("document_extractions.version_id"), primary_key=True),
    Column("position", Integer, primary_key=True),
    Column("description", Text, nullable=False), Column("sku", Text),
    Column("quantity", Numeric(20, 4)), Column("unit_of_measure", Text),
    Column("unit_price", Numeric(20, 4)), Column("discount", Numeric(20, 4)),
    Column("tax", Numeric(20, 4)), Column("line_total", Numeric(20, 4)),
    Column("page_number", Integer, nullable=False), Column("source_text", Text, nullable=False),
    ForeignKeyConstraint(["version_id", "page_number"], ["document_pages.version_id", "document_pages.page_number"]),
)
field_evidence = Table(
    "field_evidence", metadata,
    Column("version_id", ForeignKey("document_extractions.version_id"), primary_key=True),
    Column("field", Text, primary_key=True), Column("page_number", Integer, nullable=False),
    Column("source_text", Text, nullable=False), Column("normalized_value", Text, nullable=False),
    Column("method", Text, nullable=False), Column("validation_outcome", Text, nullable=False),
    Column("provider", Text), Column("model", Text),
    ForeignKeyConstraint(["version_id", "page_number"], ["document_pages.version_id", "document_pages.page_number"]),
)

matching_results = Table(
    "matching_results", metadata, key(), created(),
    Column("organization_id", BigInteger, nullable=False),
    Column("created_by", BigInteger, nullable=False),
    Column("invoice_version_id", BigInteger, nullable=False),
    Column("po_version_id", BigInteger, nullable=False),
    ForeignKeyConstraint(["invoice_version_id", "organization_id"], ["document_versions.id", "document_versions.organization_id"]),
    ForeignKeyConstraint(["po_version_id", "organization_id"], ["document_versions.id", "document_versions.organization_id"]),
    Column("fingerprint", String(64), nullable=False),
    Column("absolute_tolerance", Numeric(20, 4), nullable=False),
    Column("percentage_tolerance", Numeric(8, 4), nullable=False),
    Column("outcome", Text, nullable=False),
    Column("invoice", JSONB, nullable=False), Column("purchase_order", JSONB, nullable=False),
    Column("po_tracking", JSONB),
    Column("goods_receipt", JSONB),
    ForeignKeyConstraint(["organization_id", "created_by"],
                         ["memberships.organization_id", "memberships.user_id"]),
    UniqueConstraint("organization_id", "fingerprint"),
    UniqueConstraint("id", "organization_id", name="matching_result_tenant"),
    Index("ix_matching_results_tenant_po", "organization_id", "po_version_id", "id"),
    CheckConstraint("outcome IN ('exact', 'within_tolerance', 'discrepancy', 'insufficient')",
                    name="matching_outcome"),
)
matching_discrepancies = Table(
    "matching_discrepancies", metadata,
    Column("comparison_id", ForeignKey("matching_results.id"), primary_key=True),
    Column("position", Integer, primary_key=True),
    Column("severity", Text, nullable=False), Column("field", Text, nullable=False),
    Column("detail", JSONB, nullable=False),
    CheckConstraint("severity IN ('discrepancy', 'within_tolerance', 'insufficient')",
                    name="discrepancy_severity"),
)

field_corrections = Table(
    "field_corrections", metadata, key(), created(),
    Column("organization_id", BigInteger, nullable=False),
    Column("actor_id", BigInteger, nullable=False),
    Column("version_id", BigInteger, nullable=False),
    Column("operation_id", String(36), nullable=False),
    Column("field", Text, nullable=False),
    Column("previous_value", Text), Column("corrected_value", Text), Column("line_key", String(64)),
    Column("reason", Text, nullable=False), Column("original_evidence", JSONB),
    ForeignKeyConstraint(["version_id", "organization_id"],
                         ["document_versions.id", "document_versions.organization_id"]),
    ForeignKeyConstraint(["organization_id", "actor_id"],
                         ["memberships.organization_id", "memberships.user_id"]),
    UniqueConstraint("organization_id", "operation_id", name="unique_correction_operation"),
    Index("ix_corrections_version_field", "version_id", "field", "id"),
    Index("ix_field_corrections_actor_id", "actor_id"),
)

audit_events = Table(
    "audit_events", metadata, key(), created(),
    Column("organization_id", BigInteger, nullable=False),
    Column("actor_id", BigInteger, nullable=False),
    Column("document_id", BigInteger, nullable=False),
    Column("version_id", BigInteger, nullable=False),
    Column("action", Text, nullable=False), Column("request_id", String(32), nullable=False),
    Column("record_id", BigInteger, nullable=False), Column("operation_id", String(36)),
    UniqueConstraint("organization_id", "operation_id", name="unique_audit_operation"),
    ForeignKeyConstraint(["document_id", "organization_id"],
                         ["documents.id", "documents.organization_id"]),
    ForeignKeyConstraint(["version_id", "organization_id"],
                         ["document_versions.id", "document_versions.organization_id"]),
    ForeignKeyConstraint(["organization_id", "actor_id"],
                         ["memberships.organization_id", "memberships.user_id"]),
    UniqueConstraint("organization_id", "action", "record_id", "version_id", "request_id", name="unique_audit_request"),
    Index("ix_audit_events_document", "organization_id", "document_id", "id"),
)

review_cases = Table(
    "review_cases", metadata, key(), created(),
    Column("organization_id", BigInteger, nullable=False),
    Column("comparison_id", BigInteger, nullable=False, unique=True),
    Column("requested_by", BigInteger),
    Column("assigned_to", BigInteger), Column("due_date", Date),
    ForeignKeyConstraint(["organization_id", "assigned_to"], ["memberships.organization_id", "memberships.user_id"]),
    Column("status", Text, nullable=False),
    CheckConstraint("status IN ('pending', 'accepted', 'rejected', 'correction_requested')", name="review_status"),
    ForeignKeyConstraint(["comparison_id", "organization_id"], ["matching_results.id", "matching_results.organization_id"]),
    ForeignKeyConstraint(["organization_id", "requested_by"], ["memberships.organization_id", "memberships.user_id"]),
    UniqueConstraint("id", "organization_id", name="review_case_tenant"),
    Index("ix_review_cases_queue", "organization_id", "status", "id"),
)

review_decisions = Table(
    "review_decisions", metadata, key(), created(),
    Column("organization_id", BigInteger, nullable=False),
    Column("case_id", BigInteger, nullable=False, unique=True),
    Column("reviewer_id", BigInteger, nullable=False),
    Column("operation_id", String(36), nullable=False),
    Column("decision", Text, nullable=False), Column("reason", Text, nullable=False),
    CheckConstraint("decision IN ('accepted', 'rejected', 'correction_requested')", name="review_decision"),
    ForeignKeyConstraint(["case_id", "organization_id"], ["review_cases.id", "review_cases.organization_id"]),
    ForeignKeyConstraint(["organization_id", "reviewer_id"], ["memberships.organization_id", "memberships.user_id"]),
    UniqueConstraint("organization_id", "operation_id", name="unique_review_operation"),
)

indexing_jobs = Table(
    "indexing_jobs", metadata,
    Column("version_id", ForeignKey("document_versions.id"), primary_key=True),
    Column("status", Text, nullable=False), Column("chunk_count", Integer, nullable=False, server_default="0"),
    Column("embedding_model", Text), Column("note", Text), created(),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    CheckConstraint("status IN ('queued', 'ready', 'keyword_only', 'empty')", name="index_status"),
    Index("ix_indexing_jobs_status_version", "status", "version_id"),
)

document_chunks = Table(
    "document_chunks", metadata, key(),
    Column("organization_id", BigInteger, nullable=False), Column("version_id", BigInteger, nullable=False),
    Column("page_number", Integer, nullable=False), Column("position", Integer, nullable=False),
    Column("start_offset", Integer, nullable=False), Column("end_offset", Integer, nullable=False),
    Column("source_text", Text, nullable=False),
    Column("keywords", TSVECTOR, Computed("to_tsvector('simple'::regconfig, source_text)", persisted=True)),
    Column("embedding", Vector(384)), Column("embedding_model", Text),
    ForeignKeyConstraint(["version_id", "organization_id"],
                         ["document_versions.id", "document_versions.organization_id"]),
    ForeignKeyConstraint(["version_id", "page_number"],
                         ["document_pages.version_id", "document_pages.page_number"]),
    UniqueConstraint("version_id", "page_number", "position"),
    Index("ix_document_chunks_org_version", "organization_id", "version_id"),
    Index("ix_document_chunks_keywords", "keywords", postgresql_using="gin"),
)

WORKFLOW_STATES = (
    "CREATED", "QUEUED", "EXTRACTING", "MATCHING", "INVESTIGATING",
    "AWAITING_REVIEW", "COMPLETED", "FAILED", "CANCELLED",
)

workflow_executions = Table(
    "workflow_executions", metadata, key(), created(),
    Column("organization_id", BigInteger, nullable=False),
    Column("creator_id", BigInteger, nullable=False),
    Column("operation_id", String(36), nullable=False),
    Column("invoice_version_id", BigInteger, nullable=False),
    Column("requested_po_version_id", BigInteger),
    Column("po_version_id", BigInteger),
    Column("comparison_id", BigInteger),
    Column("review_case_id", BigInteger),
    Column("state", Text, nullable=False),
    Column("retry_count", Integer, nullable=False, server_default="0"),
    Column("absolute_tolerance", Numeric(20, 4), nullable=False),
    Column("percentage_tolerance", Numeric(8, 4), nullable=False),
    Column("advisory", JSONB),
    Column("error", Text),
    Column("next_run_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    CheckConstraint("state IN " + repr(WORKFLOW_STATES), name="workflow_state"),
    CheckConstraint("retry_count BETWEEN 0 AND 3", name="workflow_retries"),
    ForeignKeyConstraint(["organization_id", "creator_id"], ["memberships.organization_id", "memberships.user_id"]),
    ForeignKeyConstraint(["invoice_version_id", "organization_id"],
                         ["document_versions.id", "document_versions.organization_id"]),
    ForeignKeyConstraint(["requested_po_version_id", "organization_id"],
                         ["document_versions.id", "document_versions.organization_id"]),
    ForeignKeyConstraint(["po_version_id", "organization_id"],
                         ["document_versions.id", "document_versions.organization_id"]),
    ForeignKeyConstraint(["comparison_id", "organization_id"],
                         ["matching_results.id", "matching_results.organization_id"]),
    ForeignKeyConstraint(["review_case_id", "organization_id"], ["review_cases.id", "review_cases.organization_id"]),
    UniqueConstraint("organization_id", "operation_id", name="unique_workflow_operation"),
    UniqueConstraint("id", "organization_id", name="workflow_tenant"),
    Index("ix_workflow_queue", "state", "next_run_at", "id"),
    Index("ix_workflow_org_id", "organization_id", "id"),
)

workflow_steps = Table(
    "workflow_steps", metadata, key(), created(),
    Column("organization_id", BigInteger, nullable=False),
    Column("workflow_id", BigInteger, nullable=False, index=True),
    Column("actor_id", BigInteger),
    Column("operation_id", String(36)),
    Column("action", Text, nullable=False),
    Column("from_state", Text),
    Column("state", Text, nullable=False),
    Column("message", Text, nullable=False),
    ForeignKeyConstraint(["workflow_id", "organization_id"], ["workflow_executions.id", "workflow_executions.organization_id"]),
    ForeignKeyConstraint(["organization_id", "actor_id"], ["memberships.organization_id", "memberships.user_id"]),
    CheckConstraint("state IN " + repr(WORKFLOW_STATES), name="workflow_step_state"),
    UniqueConstraint("organization_id", "operation_id", name="unique_workflow_step_operation"),
)

login_windows = Table(
    "login_windows", metadata,
    Column("bucket", String(64), primary_key=True),
    Column("window", BigInteger, primary_key=True),
    Column("attempts", Integer, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False, index=True),
)

workspace_invitations = Table(
    "workspace_invitations", metadata, key(), created(),
    Column("organization_id", BigInteger, nullable=False),
    Column("created_by", BigInteger, nullable=False),
    Column("email", Text, nullable=False), Column("role", Text, nullable=False),
    Column("token_hash", String(64), nullable=False, unique=True),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("accepted_at", DateTime(timezone=True)), Column("revoked_at", DateTime(timezone=True)),
    CheckConstraint("role IN ('admin', 'public')", name="invitation_role"),
    ForeignKeyConstraint(["organization_id", "created_by"], ["memberships.organization_id", "memberships.user_id"]),
    Index("ix_workspace_invitations_org_email", "organization_id", "email"),
)

workspace_access_events = Table(
    "workspace_access_events", metadata, key(), created(),
    Column("organization_id", BigInteger, nullable=False),
    Column("actor_id", BigInteger, nullable=False),
    Column("subject_email", Text, nullable=False), Column("action", Text, nullable=False),
    Column("previous_role", Text), Column("role", Text, nullable=False),
    Column("request_id", String(32), nullable=False),
    ForeignKeyConstraint(["organization_id", "actor_id"], ["memberships.organization_id", "memberships.user_id"]),
    Index("ix_workspace_access_events_org_id", "organization_id", "id"),
)

review_questions = Table(
    "review_questions", metadata, key(), created(),
    Column("organization_id", BigInteger, nullable=False),
    Column("case_id", BigInteger, nullable=False, index=True),
    Column("reviewer_id", BigInteger, nullable=False),
    Column("analyst_id", BigInteger, nullable=False),
    Column("operation_id", String(36), nullable=False),
    Column("finding_position", Integer, nullable=False), Column("citation", JSONB, nullable=False),
    Column("question", Text, nullable=False), Column("answer", Text), Column("answered_at", DateTime(timezone=True)),
    ForeignKeyConstraint(["case_id", "organization_id"], ["review_cases.id", "review_cases.organization_id"]),
    ForeignKeyConstraint(["organization_id", "reviewer_id"], ["memberships.organization_id", "memberships.user_id"]),
    ForeignKeyConstraint(["organization_id", "analyst_id"], ["memberships.organization_id", "memberships.user_id"]),
    UniqueConstraint("organization_id", "operation_id", name="unique_review_question_operation"),
)
