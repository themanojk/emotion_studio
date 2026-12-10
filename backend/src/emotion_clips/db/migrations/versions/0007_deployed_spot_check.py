"""Preserve the deployed spot-check flag whose original revision file is unavailable.

The live database at 0007 contains all private-media columns from f91a0006merge,
plus clips.spot_check BOOLEAN NOT NULL DEFAULT false. Reconstructed from schema
inspection; this migration does not activate any automatic review behavior.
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
