"""run progress

Jobs started from the app (scan, build) report what they are doing, so the UI can show it.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-10 06:00:00
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.add_column("runs", sa.Column("progress", JSONType, nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "progress")
