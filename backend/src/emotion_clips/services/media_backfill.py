"""Publish existing approved local assets without deleting or merging any reviewed records."""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.errors import UserError
from ..core.media import local_media, store_file
from ..core.settings import get_settings
from ..db import session_scope
from ..db.models import Clip, Project, Source, Tenant
from ..db.repo import get_project, get_tenant, lock_project
from ..pipeline.identity import NORMALIZATION, normalized_sha256


def backfill(s: Session, tenant: Tenant, apply: bool = False) -> dict[str, list[int]]:
    """List eligible sources, or publish their existing source and clip files to private storage."""
    if apply and get_settings().media_storage != "gcs":
        raise UserError("Backfill --apply requires EMOTION_CLIPS_MEDIA_STORAGE=gcs")
    result: dict[str, list[int]] = {
        "eligible": [],
        "skipped_rights": [],
        "missing": [],
        "exact_duplicates": [],
    }
    rows = s.scalars(select(Source).join(Project).where(Project.tenant_id == tenant.id).order_by(Source.id))
    for src in rows:
        if src.rights_status != "approved" or (
            src.rights_expiry and src.rights_expiry < date.today().isoformat()
        ):
            result["skipped_rights"].append(src.id)
            continue
        if not src.path or (not src.path.startswith("gs://") and not Path(src.path).is_file()):
            result["missing"].append(src.id)
            continue
        result["eligible"].append(src.id)
        if not apply:
            continue
        get_project(s, src.project.name, tenant.slug)
        lock_project(s, src.project_id)
        path = local_media(src.path)
        digest = src.normalized_sha256 or normalized_sha256(path)
        existing = s.scalar(
            select(Source).where(
                Source.project_id == src.project_id,
                Source.normalized_sha256 == digest,
                Source.id != src.id,
            )
        )
        if existing:
            # Reviewed rows cannot safely be merged automatically. Keep both originals and report.
            result["exact_duplicates"].append(src.id)
        else:
            src.normalized_sha256, src.normalization_profile = digest, NORMALIZATION
        prefix = f"tenants/{tenant.id}/projects/{src.project_id}"
        if not src.path.startswith("gs://"):
            src.path = store_file(path, f"{prefix}/raw")
        for clip in s.scalars(select(Clip).where(Clip.source_id == src.id)):
            for field in ("wav_path", "archive_path"):
                value = getattr(clip, field)
                if value and not value.startswith("gs://"):
                    local = local_media(value)
                    if local.is_file():
                        setattr(clip, field, store_file(local, f"{prefix}/clips/legacy/{clip.id}"))
                    else:
                        raise UserError(f"Clip {clip.id} is missing {field}; no records were changed")
        s.flush()
    return result


def main() -> None:
    """Dry-run by default; --apply explicitly publishes approved existing assets."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with session_scope() as session:
        result = backfill(session, get_tenant(session, args.tenant), args.apply)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
