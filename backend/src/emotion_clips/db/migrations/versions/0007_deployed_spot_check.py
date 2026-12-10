"""machine-approved clips picked for a spot check (clips.spot_check, false by default)

Written from the deployed schema before the spot-check commit reached the remote; identical to
that commit's 0007, which this file now stands for. The behaviour lives in dataset/auto.py.
"""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "f91a0006merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("clips") as batch:
        batch.add_column(sa.Column("spot_check", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("clips") as batch:
        batch.drop_column("spot_check")
