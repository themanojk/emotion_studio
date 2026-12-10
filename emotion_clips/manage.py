"""Database commands: db upgrade | sources add/list | stats."""
from __future__ import annotations

import argparse
import json

from .audio import AUDIO_EXTS, hhmmss, list_audio


def db_main(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="emotion-clips db")
    p.add_argument("action", choices=["upgrade", "url"])
    a = p.parse_args(argv)
    from .db import db_url, session_scope, upgrade
    from .db.repo import sync_categories
    if a.action == "url":
        print(db_url())
        return
    upgrade()
    with session_scope() as s:
        changed = sync_categories(s)
    print(f"Database is up to date ({_safe(db_url())})" + (f"; categories updated: {', '.join(changed)}" if changed else ""))


def sources_main(argv: list[str]) -> None:
    from pathlib import Path
    from sqlalchemy import select

    from .db import Source, session_scope
    from .db.repo import add_source
    p = argparse.ArgumentParser(prog="emotion-clips sources")
    sub = p.add_subparsers(dest="action", required=True)
    add = sub.add_parser("add", help="register audio files or folders")
    add.add_argument("paths", nargs="+")
    add.add_argument("--project", default="default")
    add.add_argument("--licence", default="own recording", help='where the audio came from, e.g. "licensed: Karya"')
    add.add_argument("--num-speakers", type=int)
    sub.add_parser("list")
    a = p.parse_args(argv)
    with session_scope() as s:
        if a.action == "add":
            files = []
            for raw in a.paths:
                path = Path(raw).expanduser()
                if path.is_dir():
                    files += list_audio(path, True)
                elif path.is_file() and path.suffix.lower() in AUDIO_EXTS:
                    files.append(path)
                else:
                    print(f"skipped (not an audio file or folder): {raw}")
            for f in files:
                src, created = add_source(s, f, a.project, a.licence, a.num_speakers)
                print(f"{'added  ' if created else 'known  '} #{src.id} {src.file_name}"
                      f"{'  ' + hhmmss(src.duration_s) if src.duration_s else ''}")
        else:
            for src in s.scalars(select(Source).order_by(Source.id)):
                dur = hhmmss(src.duration_s) if src.duration_s else "?"
                print(f"#{src.id:<4} {dur:>8}  {src.project.name:<12} {src.licence_note:<20} {src.file_name}")


def stats_main(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="emotion-clips stats")
    p.add_argument("--project")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    from .db import session_scope
    from .db.repo import dataset_summary
    with session_scope() as s:
        d = dataset_summary(s, a.project)
    if a.json:
        print(json.dumps(d, ensure_ascii=False, indent=1))
        return
    print(f"Recordings: {d['sources']} ({d['source_minutes']} min)   "
          f"Kept clips: {d['clips']} ({d['clip_minutes']} min)")
    for emotion, e in d["by_emotion"].items():
        print(f"\n  {emotion:<10} {e['clips']:>5} clips  {e['minutes']:>7.1f} min")
        for spk, v in e["speakers"].items():
            print(f"    {spk:<20} {v['clips']:>5} clips  {v['minutes']:>7.1f} min")
    if d["moments"]:
        print("\nMoments by decision:")
        for cat, decs in d["moments"].items():
            print(f"  {cat:<10} " + "  ".join(f"{k} {v}" for k, v in sorted(decs.items())))


def _safe(url: str) -> str:
    """URL without the password."""
    from sqlalchemy.engine import make_url
    return make_url(url).render_as_string(hide_password=True)
