"""a project may waive the second listener

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10 06:20:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("projects") as b:
        b.add_column(
            sa.Column("require_second_listener", sa.Boolean(), nullable=False, server_default=sa.true())
        )


def downgrade() -> None:
    with op.batch_alter_table("projects") as b:
        b.drop_column("require_second_listener")
