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
import random
import sys
import time
from pathlib import Path

from . import asr as asr_mod
from .asr import VoskASR, WhisperASR
from .audio import hhmmss, list_audio, load_audio, log, pick_device, resample
from .categories import get_category
from .clips import Writer, load_moments, process_file
from .detect import SoundDetector
from .speakers import DEFAULT_DIAR_MODEL, EMB_SR, SpeakerEmbedder, SpeakerRegistry, build_diarizer

LAUGH = get_category("laugh")


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="emotion-clips build", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_argument_group("input / output")
    g.add_argument("--input", required=True, help="An audio file, or a folder of them (searched recursively)")
    g.add_argument("--no-recursive", action="store_true", help="Only the top level of --input")
    g.add_argument("--out", default="data/build", help="Output folder (default data/build)")
    g.add_argument("--max-files", type=int, default=0, help="Stop after this many files (0 = all)")
    g.add_argument("--redo", action="store_true", help="Process files again even if already done")
    g.add_argument("--language", default="hi", help="Speech language for Whisper: hi (default), en, mr, ... or auto")
    g.add_argument("--neutral-ratio", type=float, default=0.2,
                   help="Neutral clips of the same speakers per laughing clip (default 0.2)")

    g = p.add_argument_group("speakers")
    g.add_argument("--diarizer", default="auto", choices=["auto", "pyannote", "lite"],
                   help="auto = pyannote if installed and HF_TOKEN works, else lite")
    g.add_argument("--diarization-model", default=DEFAULT_DIAR_MODEL)
    g.add_argument("--num-speakers", type=int, help="Exact number of speakers per file, if known")
    g.add_argument("--min-speakers", type=int)
    g.add_argument("--max-speakers", type=int)
    g.add_argument("--speaker-threshold", type=float, default=0.55,
                   help="Voice similarity (0-1) to treat two voices as the same person across files")
    g.add_argument("--known-speakers", help="Folder of reference recordings named after people, e.g. manoj.wav")
    g.add_argument("--diar-context", type=float, default=45.0,
                   help="Seconds around each laugh analysed for speakers (default 45)")
    g.add_argument("--diarize-all", action="store_true",
                   help="Diarize files even when they contain no laughter (builds the speaker registry)")
    g.add_argument("--hf-token", help="Hugging Face token (or HF_TOKEN env)")

    g = p.add_argument_group("laughter")
    g.add_argument("--threshold", type=float, default=LAUGH.threshold,
                   help="Laughter score threshold for automatic detection (default 0.08; quiet chuckles score 0.05-0.15)")
    g.add_argument("--at", help="Exact moments to cut, e.g. 17:09,41:39 or 0:17:09 (single file only)")
    g.add_argument("--moments", help="JSON exported from the diagnose page (\"Export marked laughs\"): only those moments")
    g.add_argument("--assist-threshold", type=float, default=0.1, help="Below this a stretch counts as laugh-free")
    g.add_argument("--min-laugh", type=float, default=LAUGH.min_length, help="Minimum laugh length (s)")
    g.add_argument("--merge-gap", type=float, default=0.3, help="Merge laughs closer than this (s)")
    g.add_argument("--group-gap", type=float, default=2.0, help="Laughs of one speaker closer than this share a clip")
    g.add_argument("--keep-mixed", action="store_true",
                   help="Keep clips where someone else also laughs (default: skip them)")

    g = p.add_argument_group("clips")
    g.add_argument("--ctx-before", type=float, default=5.0)
    g.add_argument("--ctx-after", type=float, default=4.0)
    g.add_argument("--max-len", type=float, default=20.0)
    g.add_argument("--min-words", type=int, default=3)
    g.add_argument("--max-overlap", type=float, default=0.15,
                   help="Skip clips where other speakers talk over more than this fraction")
    g.add_argument("--max-music", type=float, default=0.4)
    g.add_argument("--max-crowd", type=float, default=0.3)
    g.add_argument("--min-hindi-prob", type=float, default=0.5)
    g.add_argument("--min-logprob", type=float, default=-0.8, help="Whisper only: transcript confidence floor")

    g = p.add_argument_group("transcription")
    g.add_argument("--asr", default="vosk", choices=["vosk", "whisper"], help="Transcriber (default vosk)")
    g.add_argument("--vosk-model", default="vosk-model-hi-0.22",
                   help="Vosk model name or local folder (default the big Hindi model; "
                        "vosk-model-small-hi-0.22 needs far less memory)")
    g.add_argument("--min-word-conf", type=float, default=0.6,
                   help="Vosk: skip clips whose average word confidence is below this")
    g.add_argument("--whisper-model", default="large-v3-turbo")
    g.add_argument("--device", default="auto", help="cuda | cpu | auto")
    g.add_argument("--seed", type=int, default=0)
    g.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def build_main(argv=None) -> None:
    args = parse_args(argv)
    random.seed(args.seed)
    args.language = args.language.lower()
    asr_mod.LANGUAGE = None if args.language == "auto" else args.language
    src = Path(args.input).expanduser()
    if src.is_file():                       # a single audio file
        files, src = [src], src.parent
    elif src.is_dir():
        files = list_audio(src, not args.no_recursive)
    else:
        raise SystemExit(f"Not found: {src}")
    if args.max_files:
        files = files[:args.max_files]
    if not files:
        raise SystemExit(f"No audio files found in {src}")

    marks = load_moments(args, files)
    if marks:
        files = [f for f in files if f.name in marks]
        if not files:
            raise SystemExit(f"None of the marked files ({', '.join(marks)}) are in {args.input}")
        args.redo = True   # marked moments always re-cut
        log("Using your marked moments: " + "; ".join(f"{k}: {', '.join(hhmmss(t) for t in v)}" for k, v in marks.items()))
    device = pick_device(args.device)
    out = Path(args.out)
    writer = Writer(out)
    registry = SpeakerRegistry(out / "speakers", args.speaker_threshold)
    log(f"{len(files)} audio files in {src} | language {args.language} | asr {args.asr} | device {device} | "
        f"{writer.laugh_n} laughing + {writer.neutral_n} neutral clips already in {out}")

    embedder = SpeakerEmbedder(device)
    if args.known_speakers:
        for ref in list_audio(Path(args.known_speakers).expanduser(), False):
            y, sr = load_audio(ref)
            sid = registry.enroll(ref.stem, embedder.embed(resample(y, sr, EMB_SR)), ref.name)
            log(f"Enrolled known speaker '{ref.stem}' as {sid}")
        registry.save()

    asr_holder: dict = {}

    def get_asr():
        if "asr" not in asr_holder:
            if args.asr == "vosk":
                if args.language not in ("hi", "auto"):
                    log(f"Note: --language {args.language} with Vosk: use a Vosk model for that language")
                asr_holder["asr"] = VoskASR(args.vosk_model)
            else:
                asr_holder["asr"] = WhisperASR(args.whisper_model, device)
        return asr_holder["asr"]

    ctx = {"detector": SoundDetector(device), "embedder": embedder, "registry": registry,
           "diarizer": build_diarizer(args, embedder, device), "get_asr": get_asr}
    totals: dict[str, int] = {}
    try:
        for i, path in enumerate(files, 1):
            rel_name = path.relative_to(src).as_posix()
            st = path.stat()
            stamp = f"{st.st_size}:{int(st.st_mtime)}"
            if writer.is_done(rel_name, stamp) and not args.redo:
                continue
            t0 = time.time()
            try:
                stats = process_file(path, rel_name, ctx, args, writer, totals, marks.get(path.name))
            except Exception as e:
                log(f"[{i}/{len(files)}] {rel_name}: failed ({e})")
                totals["failed_files"] = totals.get("failed_files", 0) + 1
                continue
            for k, v in stats.items():
                if isinstance(v, int):
                    totals[k] = totals.get(k, 0) + v
            writer.mark_done(rel_name, stamp)
            log(f"[{i}/{len(files)}] {rel_name} ({stats.get('minutes', 0)} min): {stats['laughs']} laughs, "
                f"{stats['kept']} kept, {stats['neutral']} neutral | strongest laughter score "
                f"{stats.get('peak_laugh', 0):.2f} (threshold {args.threshold}), "
                f"{stats.get('seconds_over_0.1', 0)}s scoring over 0.1 ({time.time() - t0:.0f}s)")
    finally:
        writer.close()
        registry.save()
    log(f"Done. Totals: {totals}")
    log(f"Dataset: {writer.laugh_n} laughing + {writer.neutral_n} neutral clips in {out}")
    for sid, e in sorted(registry.meta.items()):
        if e.get("clips"):
            log(f"  {sid}{' (' + e['name'] + ')' if e.get('name') else ''}: {e['laugh_clips']} laughing clips, "
                f"{e['clips']} total, {e['seconds']:.0f}s, in {len(e['files'])} file(s)")


COMMANDS = {"db": "upgrade: create or migrate the database",
            "sources": "add PATH... | list: register recordings",
            "stats": "clips and minutes per emotion and speaker",
            "build": "find laughs + speakers and cut tagged clips",
            "diagnose": "what the detector hears in one file",
            "app": "start the local web app"}


def entry() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    rest = sys.argv[2:]
    if cmd in ("db", "sources", "stats"):
        from . import manage
        getattr(manage, f"{cmd}_main")(rest)
    elif cmd == "build":
        build_main(rest)
    elif cmd == "diagnose":
        from .diagnose import main as diag
        sys.argv = ["emotion-clips diagnose", *rest]
        diag()
    elif cmd == "app":
        from .app.server import main as app
        sys.argv = ["emotion-clips app", *rest]
        app()
    else:
        print(__doc__)
        for k, v in COMMANDS.items():
            print(f"  {k:<10} {v}")
        raise SystemExit(0 if cmd in ("", "-h", "--help") else 2)


if __name__ == "__main__":
    entry()
