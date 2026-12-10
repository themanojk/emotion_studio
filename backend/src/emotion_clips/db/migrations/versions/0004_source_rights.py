"""rights per recording

Permission to use a recording is decided once, for the recording; its clips copy it.
Recordings whose clips all already share one rights decision take it over.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-10 06:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("sources") as b:
        b.add_column(sa.Column("rights_status", sa.String(20), nullable=False, server_default="pending"))
        b.add_column(sa.Column("rights_evidence_ref", sa.String(300), nullable=True))
        b.add_column(sa.Column("rights_scope", sa.Text(), nullable=True))
        b.add_column(sa.Column("rights_expiry", sa.String(30), nullable=True))
        b.add_column(sa.Column("rights_set_by_id", sa.Integer(), nullable=True))
        b.add_column(sa.Column("rights_set_at", sa.DateTime(timezone=True), nullable=True))
        b.create_foreign_key("fk_sources_rights_set_by", "users", ["rights_set_by_id"], ["id"])
    # a recording whose clips all carry the same approved rights already had them set once
    op.execute(
        """
        UPDATE sources SET
          rights_status = 'approved',
          rights_evidence_ref = (SELECT MIN(c.rights_evidence_ref) FROM clips c WHERE c.source_id = sources.id),
          rights_scope = (SELECT MIN(c.rights_scope) FROM clips c WHERE c.source_id = sources.id)
        WHERE EXISTS (SELECT 1 FROM clips c WHERE c.source_id = sources.id)
          AND NOT EXISTS (
            SELECT 1 FROM clips c WHERE c.source_id = sources.id AND c.rights_status <> 'approved'
          )
        """
    )


def downgrade() -> None:
    with op.batch_alter_table("sources") as b:
        b.drop_constraint("fk_sources_rights_set_by", type_="foreignkey")
        for col in (
            "rights_set_at",
            "rights_set_by_id",
            "rights_expiry",
            "rights_scope",
            "rights_evidence_ref",
            "rights_status",
        ):
            b.drop_column(col)
