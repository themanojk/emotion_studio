"""Compatibility definition for the deployed, previously missing revision 0006.

The configured database was observed at 0006 with projects.auto_approve BOOLEAN NOT NULL
DEFAULT false. This field is preserved as data only; this migration does not enable automatic
review approval. The original migration was absent from local and remote repository history.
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
