"""Merge participant tagging with the deployed spot-check revision without changing data."""
revision = "f720merge"
down_revision = ("f5bbc556ee81", "0007")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
