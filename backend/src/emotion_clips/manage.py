"""Database commands: db upgrade|seed|url|revision, sources add|list, stats, export, import."""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from .pipeline.audio import AUDIO_EXTS, hhmmss, list_audio

logger = logging.getLogger(__name__)


def db_main(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="emotion-clips db")
    p.add_argument(
        "action",
        choices=["upgrade", "seed", "url", "revision", "copy"],
        help="upgrade: create or migrate the schema; seed: sample tenants and users; url: show the URL; "
        "revision: generate a migration from model changes; copy: copy everything to an empty database",
    )
    p.add_argument("-m", "--message", help="revision: what changed")
    p.add_argument(
        "--to-env",
        default="EMOTION_CLIPS_NEW_DB",
        help="copy: the variable (in the environment or .env) holding the target URL",
    )
    a = p.parse_args(argv)
    from .db import safe_url, session_scope, upgrade
    from .db.repo import seed, sync_categories

    if a.action == "url":
        print(safe_url())
        return
    if a.action == "copy":
        from .db.copy import CopyError, copy_database, target_from_env
        from .db.session import db_url

        try:
            target = target_from_env(a.to_env)
            logger.info("Copying %s -> %s", safe_url(), safe_url(target))
            rows = copy_database(db_url(), target)
        except CopyError as e:
            raise SystemExit(f"Not copied: {e}") from e
        logger.info(
            "Copied %d rows in %d tables; counts match. Now put the same URL in EMOTION_CLIPS_DB "
            "(in .env, instead of %s) and restart `make dev`.",
            sum(rows.values()),
            len(rows),
            a.to_env,
        )
        return
    if a.action == "revision":
        if not a.message:
            p.error("revision needs -m 'what changed'")
        from alembic import command

        from .db.session import alembic_config

        command.revision(alembic_config(), message=a.message, autogenerate=True)
        logger.info("Review the new file in db/migrations/versions/ before running `make migrate`")
        return
    if a.action == "upgrade":
        logger.info("Migrating %s", safe_url())
        upgrade()
        with session_scope() as s:
            changed = sync_categories(s)
        logger.info(
            "Database is up to date%s", f"; categories updated: {', '.join(changed)}" if changed else ""
        )
    else:
        with session_scope() as s:
            seed(s)


def sources_main(argv: list[str]) -> None:
    from sqlalchemy import select

    from .db import Project, Source, session_scope
    from .db.repo import acting_user, get_tenant
    from .services.library import save_upload

    p = argparse.ArgumentParser(prog="emotion-clips sources")
    p.add_argument("--tenant", help="tenant slug (default from settings)")
    sub = p.add_subparsers(dest="action", required=True)
    add = sub.add_parser("add", help="register audio files or folders")
    add.add_argument("paths", nargs="+")
    add.add_argument(
        "--permission", action="store_true", help="confirm authorization to ingest for TTS training"
    )
    add.add_argument("--evidence-ref")
    add.add_argument("--project", default="default")
    add.add_argument(
        "--licence", default="own recording", help='where the audio came from, e.g. "licensed: Karya"'
    )
    add.add_argument("--num-speakers", type=int)
    sub.add_parser("list")
    a = p.parse_args(argv)
    with session_scope() as s:
        if a.action == "add":
            files: list[Path] = []
            for raw in a.paths:
                path = Path(raw).expanduser()
                if path.is_dir():
                    found = list_audio(path, True)
                    logger.debug("%s: %d audio files", path, len(found))
                    files += found
                elif path.is_file() and path.suffix.lower() in AUDIO_EXTS:
                    files.append(path)
                else:
                    logger.warning("Skipped (not an audio file or folder): %s", raw)
            added = 0
            for f in files:
                tenant = get_tenant(s, a.tenant)
                with f.open("rb") as stream:
                    src, created = save_upload(
                        s,
                        tenant,
                        acting_user(s, tenant),
                        f.name,
                        stream,
                        a.project,
                        a.permission,
                        a.evidence_ref,
                    )
                if created:
                    src.licence_note, src.num_speakers = a.licence, a.num_speakers
                added += created
                print(
                    f"{'added' if created else 'known':<6} #{src.id} {src.file_name}"
                    f"{'  ' + hhmmss(src.duration_s) if src.duration_s else ''}"
                )
            logger.info("%d new, %d already known", added, len(files) - added)
        else:
            t = get_tenant(s, a.tenant)
            rows = s.scalars(
                select(Source).join(Project).where(Project.tenant_id == t.id).order_by(Source.id)
            )
            for src in rows:
                dur = hhmmss(src.duration_s) if src.duration_s else "?"
                print(f"#{src.id:<4} {dur:>8}  {src.project.name:<12} {src.licence_note:<20} {src.file_name}")


def stats_main(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="emotion-clips stats")
    p.add_argument("--tenant")
    p.add_argument("--project")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    from .db import session_scope
    from .db.repo import dataset_summary

    with session_scope() as s:
        d = dataset_summary(s, a.project, a.tenant)
    if a.json:
        print(json.dumps(d, ensure_ascii=False, indent=1))
        return

    def hm(hours: float) -> str:
        return f"{hours * 60:8.1f} min"

    print(f"Recordings: {d['sources']}  raw {hm(d['raw_source_hours'])}")
    print(f"Clips: {d['clips']}  " + "  ".join(f"{k} {v}" for k, v in d["clips_by_review_status"].items()))
    print(f"  candidate  {hm(d['candidate_hours'])}")
    print(f"  approved   {hm(d['approved_hours'])}")
    print(f"  unreviewed {hm(d['unreviewed_hours'])}  (no reviewed delivery span yet: unknown, not neutral)")
    print(f"  training eligible {d['training_eligible_clips']} clips {hm(d['training_eligible_hours'])}")
    print("\nReviewed time per delivery label (overlaps counted once):")
    for label, v in d["labels"].items():
        print(f"  {label:<24} reviewed {hm(v['reviewed_hours'])}   approved {hm(v['approved_hours'])}")
    for title, key in (("speaker", "by_speaker"), ("language", "by_language")):
        if d[key]:
            print(f"\nBy {title}:")
            for who, labels in d[key].items():
                print(f"  {who:<20} " + "  ".join(f"{k} {v * 60:.1f} min" for k, v in labels.items()))
    if d["machine_moments"]:
        print("\nMachine laughter moments: " + "  ".join(f"{k} {v}" for k, v in d["machine_moments"].items()))


def export_main(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="emotion-clips export", description="Write a dataset package.")
    p.add_argument("--out", required=True, help="new, empty folder for the package")
    p.add_argument("--tenant")
    p.add_argument("--project", default="default")
    p.add_argument(
        "--scope",
        choices=["all", "approved", "eligible"],
        default="all",
        help="all current clips (default), only approved ones, or only training-eligible ones",
    )
    p.add_argument("--no-zip", action="store_true", help="skip the .zip next to the folder")
    p.add_argument("--title", help="heading of index.html")
    a = p.parse_args(argv)
    from .dataset.package import export_package
    from .db import session_scope

    with session_scope() as s:
        r = export_package(s, Path(a.out), a.project, a.tenant, a.scope, not a.no_zip, a.title)
    print(
        f"{r.clips} clips, {r.minutes} min -> {r.path}" + (f"  (+ {r.zip_path.name})" if r.zip_path else "")
    )
    print(f"Open {r.path / 'index.html'} to listen and check.")


def import_main(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="emotion-clips import", description="Load a dataset package.")
    p.add_argument("folder", help="package folder with manifest.jsonl")
    p.add_argument("--tenant")
    p.add_argument("--project", default="default")
    a = p.parse_args(argv)
    from .dataset.package import import_package
    from .db import session_scope

    with session_scope() as s:
        c = import_package(s, Path(a.folder), a.project, a.tenant)
    print(f"{c['records']} records ({c['new']} new, {c['updated']} updated), {c['sources']} new recordings")
