"""Record the current attempt's start and finish times."""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"


def upgrade() -> None:
    """Add nullable observations without guessing times for existing jobs."""
    op.add_column("reconstruction_jobs", sa.Column("started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("reconstruction_jobs", sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    """Drop the lifecycle observations added by this revision."""
    op.drop_column("reconstruction_jobs", "finished_at")
    op.drop_column("reconstruction_jobs", "started_at")
