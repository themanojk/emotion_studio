"""a project may approve built clips automatically (projects.auto_approve, off by default)

Written from the deployed schema before the auto-approve commit reached the remote; identical to
that commit's 0006, which this file now stands for. The behaviour lives in dataset/auto.py.
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("projects") as batch:
        batch.add_column(sa.Column("auto_approve", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("projects") as batch:
        batch.drop_column("auto_approve")
