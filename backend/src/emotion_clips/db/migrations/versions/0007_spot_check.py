"""machine-approved clips picked for a spot check

Revision ID: 0007
Revises: f91a0006merge
Create Date: 2026-12-10 14:15:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "f91a0006merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("clips") as b:
        b.add_column(sa.Column("spot_check", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("clips") as b:
        b.drop_column("spot_check")
