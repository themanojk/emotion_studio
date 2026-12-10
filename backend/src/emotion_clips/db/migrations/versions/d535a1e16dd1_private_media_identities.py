"""private media identities

Revision ID: d535a1e16dd1
Revises: 0005
Create Date: 2026-12-10 13:37:15.430724
"""

from alembic import op
import sqlalchemy as sa


revision = "d535a1e16dd1"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Nullable identities preserve existing rows without guessing YouTube provenance.
    op.create_table(
        "source_videos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("video_id", sa.String(length=11), nullable=False),
        sa.Column("evidence_ref", sa.Text(), nullable=False),
        sa.Column("authorized_by_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["authorized_by_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "video_id", name="uq_source_videos_identity"),
    )
    with op.batch_alter_table("sources", schema=None) as batch_op:
        batch_op.add_column(sa.Column("normalized_sha256", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("normalization_profile", sa.String(length=60), nullable=True))
        batch_op.add_column(sa.Column("youtube_video_id", sa.String(length=11), nullable=True))
        batch_op.create_unique_constraint("uq_sources_normalized", ["project_id", "normalized_sha256"])
        batch_op.create_unique_constraint("uq_sources_youtube", ["project_id", "youtube_video_id"])


def downgrade() -> None:

    with op.batch_alter_table("sources", schema=None) as batch_op:
        batch_op.drop_constraint("uq_sources_youtube", type_="unique")
        batch_op.drop_constraint("uq_sources_normalized", type_="unique")
        batch_op.drop_column("youtube_video_id")
        batch_op.drop_column("normalization_profile")
        batch_op.drop_column("normalized_sha256")

    op.drop_table("source_videos")
