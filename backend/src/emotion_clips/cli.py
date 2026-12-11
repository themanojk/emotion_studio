"""Command line: emotion-clips db | sources | stats | build | diagnose | app

  emotion-clips db upgrade
  emotion-clips sources add data/learn.mp3 --num-speakers 1
  emotion-clips stats

  emotion-clips build --input learn.mp3 --at 17:09,41:39 --num-speakers 1 -v
  emotion-clips build --input ./audio --vosk-model vosk-model-small-hi-0.22
  emotion-clips diagnose learn.mp3
  emotion-clips app            # http://127.0.0.1:8765

`build` is the prototype's laugh_speakers.py: find laughs (or use the moments you marked),
work out who laughed, transcribe with Vosk Hindi, cut and tag clips.
"""

from __future__ import annotations

import argparse
import logging
import os
import random
import sys
import time
from pathlib import Path

from .core.categories import get_category
from .core.errors import UserError
from .core.logging import bind_context, reset_context, setup_logging
from .core.settings import get_settings
from .pipeline import asr as asr_mod
from .pipeline.asr import VoskASR, WhisperASR
from .pipeline.audio import hhmmss, list_audio, load_audio, pick_device, resample
from .pipeline.clips import Writer, load_moments, process_file
from .pipeline.detect import SavedScores, SoundDetector
from .pipeline.speakers import DEFAULT_DIAR_MODEL, EMB_SR, SpeakerEmbedder, SpeakerRegistry, build_diarizer

logger = logging.getLogger(__name__)
LAUGH = get_category("laugh")


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="emotion-clips build", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    g = p.add_argument_group("input / output")
    g.add_argument(
        "--permission", action="store_true", help="confirm authorization to process for TTS training"
    )
    g.add_argument("--evidence-ref", help="permission record reference")
    g.add_argument("--input", required=True, help="An audio file, or a folder of them (searched recursively)")
    g.add_argument("--no-recursive", action="store_true", help="Only the top level of --input")
    g.add_argument("--out", default="data/build", help="Output folder (default data/build)")
    g.add_argument("--max-files", type=int, default=0, help="Stop after this many files (0 = all)")
    g.add_argument("--redo", action="store_true", help="Process files again even if already done")
    g.add_argument(
        "--language", default="hi", help="Speech language for Whisper: hi (default), en, mr, ... or auto"
    )
    g.add_argument("--tenant", help="Tenant slug (default from settings)")
    g.add_argument("--project", default="default", help="Database project the recordings belong to")
    g.add_argument(
        "--licence", default="own recording", help="Where the audio came from (stored with the source)"
    )
    g.add_argument("--reviewer", default=os.environ.get("USER"), help="Name stored with marked moments")
    g.add_argument("--no-db", action="store_true", help="Only write the build folder, not the database")
    g.add_argument("--run-id", type=int, help=argparse.SUPPRESS)  # a run queued by the app
    # the scores a scan saved for this recording: a build from the app doesn't listen again
    g.add_argument("--saved-scores", type=Path, help=argparse.SUPPRESS)
    g.add_argument("--saved-turns", type=Path, help=argparse.SUPPRESS)  # an analysis's who-speaks
    g.add_argument(
        "--neutral-ratio",
        type=float,
        default=0.2,
        help="Neutral clips of the same speakers per laughing clip (default 0.2)",
    )

    g = p.add_argument_group("speakers")
    g.add_argument(
        "--diarizer",
        default="auto",
        choices=["auto", "pyannote", "lite"],
        help="auto = pyannote if installed and HF_TOKEN works, else lite",
    )
    g.add_argument("--diarization-model", default=DEFAULT_DIAR_MODEL)
    g.add_argument("--num-speakers", type=int, help="Exact number of speakers per file, if known")
    g.add_argument("--min-speakers", type=int)
    g.add_argument("--max-speakers", type=int)
    g.add_argument(
        "--speaker-threshold",
        type=float,
        default=0.55,
        help="Voice similarity (0-1) to treat two voices as the same person across files",
    )
    g.add_argument(
        "--known-speakers", help="Folder of reference recordings named after people, e.g. manoj.wav"
    )
    g.add_argument(
        "--diar-context",
        type=float,
        default=45.0,
        help="Seconds around each laugh analysed for speakers (default 45)",
    )
    g.add_argument(
        "--diarize-all",
        action="store_true",
        help="Diarize files even when they contain no laughter (builds the speaker registry)",
    )
    g.add_argument(
        "--hf-token", help="Hugging Face token (default: HF_TOKEN from .env, then the environment)"
    )

    g = p.add_argument_group("laughter")
    g.add_argument(
        "--threshold",
        type=float,
        default=LAUGH.threshold,
        help=f"Laughter score threshold for automatic detection (default {LAUGH.threshold}; quiet chuckles score 0.05-0.15)",
    )
    g.add_argument("--at", help="Exact moments to cut, e.g. 17:09,41:39 or 0:17:09 (single file only)")
    g.add_argument(
        "--moments", help='JSON exported from the diagnose page ("Export marked laughs"): only those moments'
    )
    g.add_argument(
        "--assist-threshold", type=float, default=0.1, help="Below this a stretch counts as laugh-free"
    )
    g.add_argument("--min-laugh", type=float, default=LAUGH.min_length, help="Minimum laugh length (s)")
    g.add_argument("--merge-gap", type=float, default=0.3, help="Merge laughs closer than this (s)")
    g.add_argument(
        "--group-gap", type=float, default=2.0, help="Laughs of one speaker closer than this share a clip"
    )
    g.add_argument(
        "--keep-mixed",
        action="store_true",
        help="Keep clips where someone else also laughs (default: skip them)",
    )

    g = p.add_argument_group("clips")
    g.add_argument("--ctx-before", type=float, default=5.0)
    g.add_argument("--ctx-after", type=float, default=4.0)
    g.add_argument("--max-len", type=float, default=20.0)
    g.add_argument("--min-words", type=int, default=3)
    g.add_argument(
        "--max-overlap",
        type=float,
        default=0.15,
        help="Skip clips where other speakers talk over more than this fraction",
    )
    g.add_argument("--max-music", type=float, default=0.4)
    g.add_argument("--max-crowd", type=float, default=0.3)
    g.add_argument("--min-hindi-prob", type=float, default=0.5)
    g.add_argument(
        "--min-logprob", type=float, default=-0.8, help="Whisper only: transcript confidence floor"
    )

    g = p.add_argument_group("transcription")
    g.add_argument("--asr", default="vosk", choices=["vosk", "whisper"], help="Transcriber (default vosk)")
    g.add_argument(
        "--vosk-model",
        default="vosk-model-hi-0.22",
        help="Vosk model name or local folder (default the big Hindi model; "
        "vosk-model-small-hi-0.22 needs far less memory)",
    )
    g.add_argument(
        "--min-word-conf",
        type=float,
        default=0.6,
        help="Vosk: skip clips whose average word confidence is below this",
    )
    g.add_argument("--whisper-model", default="large-v3-turbo")
    g.add_argument("--device", default="auto", help="cuda | cpu | auto")
    g.add_argument("--seed", type=int, default=0)
    g.add_argument("-v", "--verbose", action="count", default=0, help="More detail (DEBUG logs)")
    g.add_argument("-q", "--quiet", action="store_true", help="Only warnings and errors")
    return p.parse_args(argv)


def build_main(argv=None) -> None:
    args = parse_args(argv)
    if not args.permission:
        raise SystemExit("Confirm authorized media with --permission before processing")
    random.seed(args.seed)
    args.language = args.language.lower()
    asr_mod.LANGUAGE = None if args.language == "auto" else args.language
    src = Path(args.input).expanduser()
    if src.is_file():  # a single audio file
        files, src = [src], src.parent
    elif src.is_dir():
        files = list_audio(src, not args.no_recursive)
    else:
        raise SystemExit(f"Not found: {src}")
    if args.max_files:
        files = files[: args.max_files]
    if not files:
        raise SystemExit(f"No audio files found in {src}")

    marks = load_moments(args, files)
    if marks:
        files = [f for f in files if f.name in marks]
        if not files:
            raise SystemExit(f"None of the marked files ({', '.join(marks)}) are in {args.input}")
        args.redo = True  # marked moments always re-cut
        logger.info(
            "Using your marked moments: "
            + "; ".join(f"{k}: {', '.join(hhmmss(t) for t in v)}" for k, v in marks.items())
        )
    device = pick_device(args.device)
    out = Path(args.out)
    writer = Writer(out)
    registry = SpeakerRegistry(out / "speakers", args.speaker_threshold)
    logger.info(
        f"{len(files)} audio files in {src} | language {args.language} | asr {args.asr} | device {device} | "
        f"{writer.laugh_n} laughing + {writer.neutral_n} neutral clips already in {out}"
    )

    embedder = SpeakerEmbedder(device)
    if args.known_speakers:
        for ref in list_audio(Path(args.known_speakers).expanduser(), False):
            y, sr = load_audio(ref)
            sid = registry.enroll(ref.stem, embedder.embed(resample(y, sr, EMB_SR)), ref.name)
            logger.info(f"Enrolled known speaker '{ref.stem}' as {sid}")
        registry.save()

    db = DBHook(args)
    asr_holder: dict = {}

    def get_asr():
        if "asr" not in asr_holder:
            if args.asr == "vosk":
                if args.language not in ("hi", "auto"):
                    logger.warning(
                        f"Note: --language {args.language} with Vosk: use a Vosk model for that language"
                    )
                asr_holder["asr"] = VoskASR(args.vosk_model)
            else:
                asr_holder["asr"] = WhisperASR(args.whisper_model, device)
        return asr_holder["asr"]

    ctx = {
        "detector": (
            SavedScores(args.saved_scores, lambda: SoundDetector(device))
            if args.saved_scores
            else SoundDetector(device)
        ),
        "embedder": embedder,
        "registry": registry,
        "diarizer": build_diarizer(args, embedder, device),
        "get_asr": get_asr,
    }
    totals: dict[str, int] = {}
    try:
        for i, path in enumerate(files, 1):
            rel_name = path.relative_to(src).as_posix()
            st = path.stat()
            stamp = f"{st.st_size}:{int(st.st_mtime)}"
            if writer.is_done(rel_name, stamp) and not args.redo:
                continue
            t0 = time.time()
            db.begin(path, marks.get(path.name))
            try:
                stats = process_file(path, rel_name, ctx, args, writer, totals, marks.get(path.name))
            except Exception as e:
                db.failed(e)
                logger.error(f"[{i}/{len(files)}] {rel_name}: failed ({e})", exc_info=True)
                totals["failed_files"] = totals.get("failed_files", 0) + 1
                continue
            for k, v in stats.items():
                if isinstance(v, int):
                    totals[k] = totals.get(k, 0) + v
            writer.mark_done(rel_name, stamp)
            db.done(out, rel_name, stats)
            logger.info(
                f"[{i}/{len(files)}] {rel_name} ({stats.get('minutes', 0)} min): {stats['laughs']} laughs, "
                f"{stats['kept']} kept, {stats['neutral']} neutral | strongest laughter score "
                f"{stats.get('peak_laugh', 0):.2f} (threshold {args.threshold}), "
                f"{stats.get('seconds_over_0.1', 0)}s scoring over 0.1 ({time.time() - t0:.0f}s)"
            )
    finally:
        writer.close()
        registry.save()
    logger.info(f"Done. Totals: {totals}")
    logger.info(f"Dataset: {writer.laugh_n} laughing + {writer.neutral_n} neutral clips in {out}")
    for sid, e in sorted(registry.meta.items()):
        if e.get("clips"):
            logger.info(
                f"  {sid}{' (' + e['name'] + ')' if e.get('name') else ''}: {e['laugh_clips']} laughing clips, "
                f"{e['clips']} total, {e['seconds']:.0f}s, in {len(e['files'])} file(s)"
            )


class DBHook:
    """Records each file's run, marked moments and clips in the database (skipped with --no-db)."""

    def __init__(self, args):
        self.args = args
        self.on = not args.no_db
        if self.on:
            from .db import session_scope, upgrade
            from .db.repo import sync_categories

            upgrade()
            with session_scope() as s:
                sync_categories(s)

    def begin(self, path: Path, marked: list[float] | None) -> None:
        self.ctx = bind_context(file=path.name)
        if not self.on:
            return
        from .db import Run, session_scope
        from .db.ingest import record_marks
        from .db.repo import acting_user, get_tenant, start_run
        from .services.library import save_upload

        # stored as JSON on the run: paths as text
        params = {
            k: str(v) if isinstance(v, Path) else v
            for k, v in vars(self.args).items()
            if k not in ("hf_token",)
        }
        with session_scope() as s:
            tenant = get_tenant(s, self.args.tenant)
            run = s.get(Run, self.args.run_id) if self.args.run_id else None
            if run is not None:
                from .db.models import Source
                from .services.moments import require_source_permission

                src = s.get_one(Source, run.source_id)
                if src.project.tenant_id != tenant.id:
                    raise ValueError("Run belongs to another tenant")
                require_source_permission(src)
            else:
                with path.open("rb") as stream:
                    src, created = save_upload(
                        s,
                        tenant,
                        acting_user(s, tenant),
                        path.name,
                        stream,
                        self.args.project,
                        self.args.permission,
                        self.args.evidence_ref,
                    )
                if created:
                    src.licence_note, src.num_speakers = self.args.licence, self.args.num_speakers
            models = {
                "asr": self.args.asr,
                "vosk_model": self.args.vosk_model,
                "detector": "panns-cnn14-decisionlevelmax",
            }
            run = s.get(Run, self.args.run_id) if self.args.run_id else None
            if run is None:
                run = start_run(s, "build", src, params, models)
            else:  # the app queued this run: record the build under it, keeping what the app set
                # (the CLI's own options, e.g. an empty --moments, must not wipe the app's moments)
                run.params = {**params, **run.params}
                run.versions = {**run.versions, **models}
            if marked:
                record_marks(s, src, {t: True for t in marked}, "laugh", self.args.reviewer, run.id)
            self.source_id, self.run_id = src.id, run.id
        reset_context(self.ctx)
        self.ctx = bind_context(file=path.name, source=self.source_id, run=self.run_id)
        logger.debug("Run #%s started for source #%s", self.run_id, self.source_id)

    def done(self, out: Path, rel_name: str, stats: dict) -> None:
        if not self.on:
            reset_context(self.ctx)
            return
        from .db import Run, Source, session_scope
        from .db.ingest import record_build
        from .db.repo import finish_run

        with session_scope() as s:
            src, run = s.get(Source, self.source_id), s.get(Run, self.run_id)
            counts = record_build(s, src, out, rel_name, run.id, "laugh")
            run.params = {
                **run.params,
                "stats": {k: v for k, v in stats.items() if isinstance(v, (int, float))},
            }
            run.params = {**run.params, "recorded": counts}
            finish_run(run)
        reset_context(self.ctx)

    def failed(self, e: Exception) -> None:
        if self.on:
            from .db import Run, session_scope
            from .db.repo import finish_run

            with session_scope() as s:
                finish_run(s.get(Run, self.run_id), str(e)[:2000])
            logger.debug("Run #%s marked failed", self.run_id)
        reset_context(self.ctx)


COMMANDS = {
    "db": "upgrade | seed | url: create or migrate the database, add sample tenants and users",
    "sources": "add PATH... | list: register recordings",
    "stats": "hours per delivery label, speaker and review state",
    "export": "--out FOLDER: write the dataset package (manifest.jsonl, annotations, audio)",
    "import": "FOLDER: load a dataset package into a project",
    "build": "find laughs + speakers and cut tagged clips",
    "diagnose": "what the detector hears in one file",
    "app": "start the local web app",
}


def _verbosity(argv: list[str]) -> tuple[int, list[str]]:
    """-v / -vv / --verbose / -q / --quiet anywhere in the arguments -> (verbosity, other args)."""
    v, rest = 0, []
    for x in argv:
        if x in ("-v", "--verbose"):
            v += 1
        elif x == "-vv":
            v += 2
        elif x in ("-q", "--quiet"):
            v = -1
        else:
            rest.append(x)
    return v, rest


def entry() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    verbosity, rest = _verbosity(sys.argv[2:])
    settings = get_settings()
    setup_logging(
        verbosity,
        settings.log_dir,
        settings.log_json,
        level=settings.log_level if verbosity == 0 and settings.log_level != "INFO" else None,
    )
    logger.debug(
        "emotion-clips %s %s | log file %s", cmd, " ".join(rest), settings.log_dir / "emotion-clips.log"
    )
    try:
        run_command(cmd, rest, verbosity)
    except KeyboardInterrupt:
        logger.warning("Stopped by user")
        raise SystemExit(130) from None
    except (LookupError, UserError) as e:  # missing tenant, bad package...: a message, not a stack trace
        logger.error("%s", e.args[0] if e.args else e)
        raise SystemExit(1) from None
    except SystemExit:
        raise
    except Exception:
        logger.exception("%s failed", cmd or "command")
        raise SystemExit(1) from None


def run_command(cmd: str, rest: list[str], verbosity: int) -> None:
    if cmd in ("db", "sources", "stats", "export", "import"):
        from . import manage

        getattr(manage, f"{cmd}_main")(rest)  # import_main, export_main, ...
    elif cmd == "build":
        build_main(rest + ["-v"] * max(verbosity, 0) + (["-q"] if verbosity < 0 else []))
    elif cmd == "diagnose":
        from .pipeline.diagnose import main as diag

        sys.argv = ["emotion-clips diagnose", *rest]
        diag()
    elif cmd == "app":
        from .legacy_app.server import main as app

        sys.argv = ["emotion-clips app", *rest]
        app()
    else:
        print(__doc__)
        for k, v in COMMANDS.items():
            print(f"  {k:<10} {v}")
        print(
            "\n  -v / -vv for debug logs, -q for warnings and errors only. Full log: data/logs/emotion-clips.log"
        )
        raise SystemExit(0 if cmd in ("", "-h", "--help") else 2)


if __name__ == "__main__":
    entry()
