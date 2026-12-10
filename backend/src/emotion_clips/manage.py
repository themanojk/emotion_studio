"""Database commands: db upgrade|seed|url, sources add|list, stats."""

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
        choices=["upgrade", "seed", "url"],
        help="upgrade: create or migrate the schema; seed: sample tenants and users; url: show the URL",
    )
    a = p.parse_args(argv)
    from .db import safe_url, session_scope, upgrade
    from .db.repo import seed, sync_categories

    if a.action == "url":
        print(safe_url())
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
    from .db.repo import add_source, get_tenant

    p = argparse.ArgumentParser(prog="emotion-clips sources")
    p.add_argument("--tenant", help="tenant slug (default from settings)")
    sub = p.add_subparsers(dest="action", required=True)
    add = sub.add_parser("add", help="register audio files or folders")
    add.add_argument("paths", nargs="+")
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
                src, created = add_source(s, f, a.project, a.licence, a.num_speakers, a.tenant)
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
    print(
        f"Recordings: {d['sources']} ({d['source_minutes']} min)   "
        f"Kept clips: {d['clips']} ({d['clip_minutes']} min)"
    )
    for emotion, e in d["by_emotion"].items():
        print(f"\n  {emotion:<10} {e['clips']:>5} clips  {e['minutes']:>7.1f} min")
        for spk, v in e["speakers"].items():
            print(f"    {spk:<20} {v['clips']:>5} clips  {v['minutes']:>7.1f} min")
    if d["moments"]:
        print("\nMoments by decision:")
        for cat, decs in d["moments"].items():
            print(f"  {cat:<10} " + "  ".join(f"{k} {v}" for k, v in sorted(decs.items())))
