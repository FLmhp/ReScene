"""Add composite indexes for keyset pages, audit ordering and notifications."""

from alembic import op

revision = "0013"
down_revision = "0012"


def upgrade() -> None:
    """Index the keyset, audit and notification ordering paths."""
    op.create_index("ix_assets_project_id_created_at_id", "assets", ["project_id", "created_at", "id"])
    op.create_index(
        "ix_reconstruction_jobs_project_id_created_at_id",
        "reconstruction_jobs",
        ["project_id", "created_at", "id"],
    )
    op.create_index("ix_audit_logs_created_at_id", "audit_logs", ["created_at", "id"])
    op.create_index(
        "ix_audit_logs_project_id_created_at_id",
        "audit_logs",
        ["project_id", "created_at", "id"],
    )
    op.create_index(
        "ix_notifications_user_id_created_at_id",
        "notifications",
        ["user_id", "created_at", "id"],
    )


def downgrade() -> None:
    """Drop only the indexes added by this revision."""
    op.drop_index("ix_notifications_user_id_created_at_id", table_name="notifications")
    op.drop_index("ix_audit_logs_project_id_created_at_id", table_name="audit_logs")
    op.drop_index("ix_audit_logs_created_at_id", table_name="audit_logs")
    op.drop_index("ix_reconstruction_jobs_project_id_created_at_id", table_name="reconstruction_jobs")
    op.drop_index("ix_assets_project_id_created_at_id", table_name="assets")
