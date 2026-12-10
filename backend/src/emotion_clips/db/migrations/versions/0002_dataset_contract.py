"""dataset contract (aayam-expressive-1.0)

Clips become contract records: archive + derived audio with checksums, draft and reviewed
transcript, machine suggestions, reviewed delivery spans, quality checks, rights, split and
review with revisions. Sources get a per-project number (the "1" in display number "1-221"),
users a pseudonymous reviewer handle.

Old-format clips are dropped (no clip was ever built with them on a real machine): rebuild.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-10 03:40:00
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _new_clips() -> None:
    op.create_table(
        "clips",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("uid", sa.String(length=120), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("parent_id", sa.Integer(), nullable=True),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("start_s", sa.Float(), nullable=False),
        sa.Column("end_s", sa.Float(), nullable=False),
        sa.Column("duration_s", sa.Float(), nullable=False),
        sa.Column("wav_path", sa.Text(), nullable=False),
        sa.Column("wav_sha256", sa.String(length=64), nullable=False),
        sa.Column("wav_sample_rate", sa.Integer(), nullable=False),
        sa.Column("wav_channels", sa.Integer(), nullable=False),
        sa.Column("wav_bit_depth", sa.Integer(), nullable=False),
        sa.Column("archive_path", sa.Text(), nullable=True),
        sa.Column("archive_sha256", sa.String(length=64), nullable=True),
        sa.Column("archive_sample_rate", sa.Integer(), nullable=True),
        sa.Column("archive_channels", sa.Integer(), nullable=True),
        sa.Column("archive_subtype", sa.String(length=20), nullable=True),
        sa.Column("transformations", JSONType, nullable=False),
        sa.Column("speaker_id", sa.Integer(), nullable=True),
        sa.Column("speaker_status", sa.String(length=20), nullable=False),
        sa.Column("speaker_reviewer_id", sa.Integer(), nullable=True),
        sa.Column("language_requested", JSONType, nullable=False),
        sa.Column("language_verified", JSONType, nullable=True),
        sa.Column("draft_text", sa.Text(), nullable=False),
        sa.Column("verbatim_text", sa.Text(), nullable=True),
        sa.Column("model_text", sa.Text(), nullable=True),
        sa.Column("transcript_status", sa.String(length=30), nullable=False),
        sa.Column("normalizer_version", sa.String(length=40), nullable=True),
        sa.Column("words", JSONType, nullable=False),
        sa.Column("machine_suggestions", JSONType, nullable=False),
        sa.Column("peak_dbfs", sa.Float(), nullable=True),
        sa.Column("clipped_sample_fraction", sa.Float(), nullable=True),
        sa.Column("intelligible", sa.Boolean(), nullable=True),
        sa.Column("complete_words", sa.Boolean(), nullable=True),
        sa.Column("single_speaker", sa.Boolean(), nullable=True),
        sa.Column("own_laugh", sa.Boolean(), nullable=True),
        sa.Column("no_background_or_music", sa.Boolean(), nullable=True),
        sa.Column("no_audible_artifacts", sa.Boolean(), nullable=True),
        sa.Column("transcript_correct", sa.Boolean(), nullable=True),
        sa.Column("channel_mix_reviewed", sa.Boolean(), nullable=True),
        sa.Column("rights_status", sa.String(length=20), nullable=False),
        sa.Column("rights_evidence_ref", sa.String(length=300), nullable=True),
        sa.Column("rights_scope", sa.Text(), nullable=True),
        sa.Column("rights_expiry", sa.String(length=30), nullable=True),
        sa.Column("split", sa.String(length=20), nullable=False),
        sa.Column("review_status", sa.String(length=20), nullable=False),
        sa.Column("reviewer_id", sa.Integer(), nullable=True),
        sa.Column("second_reviewer_id", sa.Integer(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejection_reasons", JSONType, nullable=False),
        sa.Column("training_eligible", sa.Boolean(), nullable=False),
        sa.Column("metrics", JSONType, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("end_s > start_s", name="ck_clip_times"),
        sa.CheckConstraint(
            "review_status IN ('draft', 'needs_correction', 'approved', 'rejected')",
            name="ck_clip_review_status",
        ),
        sa.CheckConstraint("rights_status IN ('pending', 'approved', 'rejected')", name="ck_clip_rights_status"),
        sa.CheckConstraint("split IN ('unassigned', 'train', 'validation', 'test')", name="ck_clip_split"),
        sa.CheckConstraint("speaker_status IN ('unreviewed', 'confirmed')", name="ck_clip_speaker_status"),
        sa.CheckConstraint(
            "transcript_status IN ('automatic_unreviewed', 'corrected', 'verified')",
            name="ck_clip_transcript_status",
        ),
        sa.ForeignKeyConstraint(["source_id"], ["sources.id"]),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"]),
        sa.ForeignKeyConstraint(["parent_id"], ["clips.id"]),
        sa.ForeignKeyConstraint(["speaker_id"], ["speakers.id"]),
        sa.ForeignKeyConstraint(["speaker_reviewer_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["reviewer_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["second_reviewer_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_id", "uid", name="uq_clips_source_uid"),
        sa.UniqueConstraint("source_id", "seq", name="uq_clips_source_seq"),
    )
    op.create_index("ix_clips_review", "clips", ["review_status", "training_eligible"])


def _clip_moments() -> None:
    op.create_table(
        "clip_moments",
        sa.Column("clip_id", sa.Integer(), nullable=False),
        sa.Column("moment_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["clip_id"], ["clips.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["moment_id"], ["moments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("clip_id", "moment_id"),
    )


def upgrade() -> None:
    op.drop_table("clip_moments")
    op.drop_table("clips")
    _new_clips()
    _clip_moments()
    op.create_table(
        "delivery_spans",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("clip_id", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(length=40), nullable=False),
        sa.Column("start_s", sa.Float(), nullable=False),
        sa.Column("end_s", sa.Float(), nullable=False),
        sa.Column("intensity", sa.String(length=10), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("reviewer_id", sa.Integer(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "intensity IS NULL OR intensity IN ('subtle', 'moderate', 'strong')", name="ck_span_intensity"
        ),
        sa.CheckConstraint(
            "label IN ('neutral', 'speaker_smiling', 'speaker_laughing_words', 'standalone_laughter')",
            name="ck_span_label",
        ),
        sa.CheckConstraint("start_s >= 0 AND end_s > start_s", name="ck_span_times"),
        sa.ForeignKeyConstraint(["clip_id"], ["clips.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reviewer_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_delivery_spans_clip_id", "delivery_spans", ["clip_id"])
    op.create_table(
        "clip_revisions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("clip_id", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("record", JSONType, nullable=False),
        sa.Column("changed_by_id", sa.Integer(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["changed_by_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["clip_id"], ["clips.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("clip_id", "revision", name="uq_clip_revisions_clip_revision"),
    )

    # sources: per-project number, filled in order of id for existing rows
    with op.batch_alter_table("sources") as b:
        b.add_column(sa.Column("seq", sa.Integer(), nullable=True))
        b.add_column(sa.Column("channels", sa.Integer(), nullable=True))
        b.add_column(sa.Column("codec", sa.String(length=40), nullable=True))
        b.add_column(sa.Column("original_capture_lossy", sa.Boolean(), nullable=True))
        b.add_column(sa.Column("acquisition_record_ref", sa.String(length=300), nullable=True))
        b.alter_column("path", existing_type=sa.Text(), nullable=True)
    op.execute(
        "UPDATE sources SET seq = (SELECT COUNT(*) FROM sources s2 "
        "WHERE s2.project_id = sources.project_id AND s2.id <= sources.id)"
    )
    with op.batch_alter_table("sources") as b:
        b.alter_column("seq", existing_type=sa.Integer(), nullable=False)
        b.create_unique_constraint("uq_sources_project_seq", ["project_id", "seq"])

    with op.batch_alter_table("users") as b:
        b.add_column(sa.Column("handle", sa.String(length=60), nullable=True))
        b.create_unique_constraint("uq_users_tenant_handle", ["tenant_id", "handle"])

    with op.batch_alter_table("exports") as b:
        b.add_column(sa.Column("project_id", sa.Integer(), nullable=True))
        b.add_column(sa.Column("schema_version", sa.String(length=40), nullable=True))
        b.add_column(sa.Column("manifest_sha256", sa.String(length=64), nullable=True))
        b.create_foreign_key("fk_exports_project_id", "projects", ["project_id"], ["id"])


def downgrade() -> None:
    with op.batch_alter_table("exports") as b:
        b.drop_constraint("fk_exports_project_id", type_="foreignkey")
        b.drop_column("manifest_sha256")
        b.drop_column("schema_version")
        b.drop_column("project_id")
    with op.batch_alter_table("users") as b:
        b.drop_constraint("uq_users_tenant_handle", type_="unique")
        b.drop_column("handle")
    with op.batch_alter_table("sources") as b:
        b.drop_constraint("uq_sources_project_seq", type_="unique")
        b.drop_column("acquisition_record_ref")
        b.drop_column("original_capture_lossy")
        b.drop_column("codec")
        b.drop_column("channels")
        b.drop_column("seq")
    op.drop_table("clip_revisions")
    op.drop_index("ix_delivery_spans_clip_id", table_name="delivery_spans")
    op.drop_table("delivery_spans")
    op.drop_table("clip_moments")
    op.drop_index("ix_clips_review", table_name="clips")
    op.drop_table("clips")
    op.create_table(
        "clips",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("clip_key", sa.String(length=200), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("speaker_id", sa.Integer(), nullable=True),
        sa.Column("emotion", sa.String(length=50), nullable=False),
        sa.Column("emotion_score", sa.Float(), nullable=True),
        sa.Column("start_s", sa.Float(), nullable=False),
        sa.Column("end_s", sa.Float(), nullable=False),
        sa.Column("duration_s", sa.Float(), nullable=False),
        sa.Column("audio_path", sa.Text(), nullable=False),
        sa.Column("transcript", sa.Text(), nullable=False),
        sa.Column("tagged_text", sa.Text(), nullable=False),
        sa.Column("tagged_detailed", sa.Text(), nullable=True),
        sa.Column("events", JSONType, nullable=False),
        sa.Column("words", JSONType, nullable=False),
        sa.Column("asr_conf", sa.Float(), nullable=True),
        sa.Column("other_speech", sa.Float(), nullable=True),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("drop_reason", sa.Text(), nullable=True),
        sa.Column("edited", sa.Boolean(), nullable=False),
        sa.Column("reviewed_by", sa.String(length=100), nullable=True),
        sa.Column("reviewed_by_user_id", sa.Integer(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('kept', 'dropped')", name="ck_clip_status"),
        sa.ForeignKeyConstraint(["emotion"], ["categories.name"]),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"]),
        sa.ForeignKeyConstraint(["source_id"], ["sources.id"]),
        sa.ForeignKeyConstraint(["speaker_id"], ["speakers.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_id", "clip_key"),
    )
    op.create_index("ix_clips_clip_key", "clips", ["clip_key"])
    op.create_index("ix_clips_dataset", "clips", ["status", "emotion", "speaker_id"])
    _clip_moments()
