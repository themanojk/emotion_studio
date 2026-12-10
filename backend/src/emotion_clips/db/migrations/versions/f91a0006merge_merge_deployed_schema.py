"""Join the deployed 0006 schema and the private-media migration branch without dropping data."""

revision = "f91a0006merge"
down_revision = ("e9899ccfd5bd", "0006")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
