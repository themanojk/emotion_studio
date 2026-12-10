"""Emotion Clip Studio - local web app (laugh only for now).

  1. Upload an audio file
  2. Find laughs (set the threshold; change it and the list updates instantly)
  3. Listen to each candidate, mark Laugh / Not a laugh
  4. Build clips from the marked laughs (speaker detection + Vosk Hindi transcription + <laugh> tags)
  5. Fix any transcript text, untick clips you don't want
  6. Export a ZIP: clips, transcripts, tagged text, metadata

Kept until the React frontend covers this flow. Everything stays on this Mac (data/app/). The server only listens on 127.0.0.1.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

import numpy as np

from emotion_clips.core.settings import get_settings

ROOT = get_settings().home
PAGE = (Path(__file__).resolve().parent / "page.html").read_text(encoding="utf-8")


APP_DIR = get_settings().data / "app"


JOBS = APP_DIR / "jobs"


SNIP_SR = 16000


FPS = 100


TAG_RE = re.compile(r"</?laugh(?:ing)?>")


_detector = None


_detector_lock = threading.Lock()


_jobs_lock = threading.Lock()


_running: dict[str, threading.Thread] = {}


def hhmmss(t: float) -> str:
    t = int(t)
    return f"{t // 3600:d}:{t % 3600 // 60:02d}:{t % 60:02d}"


def load_env_token() -> None:
    """HF_TOKEN from .env in the project folder, if not already set."""
    if os.environ.get("HF_TOKEN"):
        return
    for f in (ROOT / ".env",):
        if f.exists():
            for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
                m = re.match(r"\s*(?:export\s+)?HF_TOKEN\s*=\s*(.+)", line)
                if m:
                    os.environ["HF_TOKEN"] = m.group(1).strip().strip("'\"")
                    return


def job_dir(jid: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{12}", jid or ""):
        raise KeyError(jid)
    d = JOBS / jid
    if not d.exists():
        raise KeyError(jid)
    return d


def _load_json(p: Path) -> dict:
    for _ in range(5):
        try:
            return json.loads(p.read_text()) if p.exists() else {}
        except json.JSONDecodeError:  # never expected with atomic writes, but don't crash the page
            time.sleep(0.05)
    return {}


def read_state(jid: str) -> dict:
    p = job_dir(jid) / "job.json"
    with _jobs_lock:
        return _load_json(p)


def write_state(jid: str, **upd) -> dict:
    with _jobs_lock:
        p = JOBS / jid / "job.json"
        st = _load_json(p)
        st.update(upd)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1))
        os.replace(tmp, p)  # atomic: readers never see a half-written file
        return st


def log_line(jid: str, msg: str) -> None:
    with open(JOBS / jid / "log.txt", "a", encoding="utf-8") as f:
        msg = msg.rstrip()
        f.write(
            (msg if re.match(r"\[\d\d:\d\d:\d\d\]", msg) else f"[{time.strftime('%H:%M:%S')}] {msg}") + "\n"
        )


def log_tail(jid: str, n: int = 60) -> list[str]:
    p = JOBS / jid / "log.txt"
    if not p.exists():
        return []
    return p.read_text(encoding="utf-8", errors="ignore").splitlines()[-n:]


SCAN_STEPS = ["Read the audio", "Make a listening copy", "Load the laughter detector", "Listen for laughter"]


BUILD_STEPS = [
    "Start and load models",
    "Listen for laughter",
    "Find who speaks when",
    "Match voices",
    "Load the transcriber",
    "Cut and transcribe clips",
    "Finish",
]


def set_step(
    jid: str, phase: str, steps: list[str], idx: int, detail: str = "", pct: float | None = None
) -> None:
    st = read_state(jid)
    now = time.time()
    upd = {
        "phase": phase,
        "steps": steps,
        "step": idx,
        "detail": detail,
        "pct": pct,
        "progress": f"{steps[idx]}{' - ' + detail if detail else ''}",
    }
    if st.get("phase") != phase or st.get("phase_started") is None:
        upd["phase_started"] = now
        upd["phase_done"] = None
    if st.get("step") != idx or st.get("phase") != phase:
        upd["step_started"] = now
    write_state(jid, **upd)


def get_detector():
    global _detector
    with _detector_lock:
        if _detector is None:
            from emotion_clips.pipeline.audio import pick_device
            from emotion_clips.pipeline.detect import SoundDetector

            _detector = SoundDetector(pick_device("auto"))
        return _detector


def run_scan(jid: str) -> None:
    d = JOBS / jid
    try:
        st = read_state(jid)
        import soundfile as sf

        from emotion_clips.pipeline.audio import load_audio, resample

        write_state(jid, stage="scanning", error=None, phase_done=None)
        set_step(jid, "scan", SCAN_STEPS, 0, st["name"])
        log_line(jid, f"Reading {st['name']}")
        y, sr = load_audio(d / "input" / st["name"])
        dur = len(y) / sr
        write_state(jid, duration=round(dur, 2))
        log_line(jid, f"{dur / 60:.1f} min of audio at {sr} Hz")
        set_step(jid, "scan", SCAN_STEPS, 1)
        sf.write(d / "audio16k.wav", resample(y, sr, SNIP_SR), SNIP_SR, subtype="PCM_16")
        set_step(jid, "scan", SCAN_STEPS, 2, "first time downloads it" if _detector is None else "")
        det = get_detector()
        log_line(jid, "Detecting laughter, music and crowd noise")
        probs = frame_probs_with_progress(jid, det, y, sr, dur)
        np.save(d / "laugh.npy", probs["laugh"].astype(np.float32))
        np.save(d / "music.npy", probs["music"].astype(np.float32))
        np.save(d / "crowd.npy", probs["crowd"].astype(np.float32))
        lp = probs["laugh"]
        write_state(
            jid,
            stage="scanned",
            progress="",
            pct=100,
            phase_done=time.time(),
            peak=round(float(lp.max()) if lp.size else 0.0, 3),
        )
        log_line(jid, f"Done. Strongest laughter score {float(lp.max()):.3f}")
    except Exception as e:
        write_state(jid, stage="error", progress="", error=f"Scan failed: {e}")
        log_line(jid, f"ERROR: {e}")


def frame_probs_with_progress(jid: str, det, y: np.ndarray, sr: int, dur: float) -> dict:
    """SoundDetector.frame_probs, reporting a percentage as each 60 s piece is analysed."""
    from emotion_clips.pipeline.detect import SED_CHUNK_S

    def progress(k: int, n: int) -> None:
        set_step(
            jid,
            "scan",
            SCAN_STEPS,
            3,
            f"{min(dur, k * SED_CHUNK_S) / 60:.0f} of {dur / 60:.0f} min done",
            pct=round(100 * k / n),
        )

    return det.frame_probs(y, sr, progress)


def candidates(jid: str, threshold: float, min_laugh: float, limit: int = 150) -> dict:
    d = job_dir(jid)
    import soundfile as sf

    from emotion_clips.pipeline.detect import detect_laughs

    lp = np.load(d / "laugh.npy")
    music = np.load(d / "music.npy")
    crowd = np.load(d / "crowd.npy")
    regs = detect_laughs(lp, threshold, min_laugh, 0.3)
    below = False
    if not regs:  # nothing over the threshold: offer the strongest moments anyway
        below = True
        per_sec = lp[: len(lp) // FPS * FPS].reshape(-1, FPS).max(axis=1) if len(lp) >= FPS else lp
        picked: list[int] = []
        for s in np.argsort(-per_sec):
            if per_sec[s] <= 0.01:
                break
            if all(abs(int(s) - p) > 5 for p in picked):
                picked.append(int(s))
            if len(picked) == 15:
                break
        regs = []
        for s in sorted(picked):
            seg = lp[s * FPS : (s + 1) * FPS]
            pk = s + int(np.argmax(seg)) / FPS
            regs.append(
                {"start": round(pk - 0.2, 2), "end": round(pk + 0.3, 2), "peak": round(float(seg.max()), 3)}
            )
    regs = sorted(regs, key=lambda r: -r["peak"])[:limit]
    regs.sort(key=lambda r: r["start"])
    info = sf.info(str(d / "audio16k.wav"))
    total = info.frames / info.samplerate
    out = []
    (d / "snippets").mkdir(exist_ok=True)
    for r in regs:
        f0, f1 = int(r["start"] * FPS), max(int(r["start"] * FPS) + 1, int(r["end"] * FPS))
        seg = lp[f0:f1]
        t_peak = (f0 + int(np.argmax(seg))) / FPS if len(seg) else r["start"]
        cid = f"{int(t_peak * 100):08d}"
        snip = d / "snippets" / f"{cid}.wav"
        a, b = max(0.0, r["start"] - 4.0), min(total, r["end"] + 4.0)
        if not snip.exists():
            y, _ = sf.read(
                str(d / "audio16k.wav"), start=int(a * SNIP_SR), stop=int(b * SNIP_SR), dtype="float32"
            )
            sf.write(snip, y, SNIP_SR, subtype="PCM_16")
        out.append(
            {
                "id": cid,
                "t": round(t_peak, 2),
                "time": hhmmss(t_peak),
                "start": r["start"],
                "end": r["end"],
                "peak": r["peak"],
                "offset": round(t_peak - a, 1),
                "music": round(float(music[f0:f1].mean()) if f1 > f0 else 0.0, 3),
                "crowd": round(float(crowd[f0:f1].mean()) if f1 > f0 else 0.0, 3),
                "snippet": f"/media/{jid}/snippets/{cid}.wav",
            }
        )
    return {"candidates": out, "below_threshold": below, "threshold": threshold}


def run_build(jid: str, opts: dict) -> None:
    d = JOBS / jid
    try:
        st = read_state(jid)
        moments = [float(t) for t in opts.get("moments", [])]
        if not moments:
            raise ValueError("No laughs marked")
        (d / "moments.json").write_text(
            json.dumps({"file": st["name"], "laughs": [f"{t:.2f}" for t in moments]})
        )
        out = d / "out"
        if out.exists():  # each build starts clean
            import shutil

            shutil.rmtree(out)
        cmd = [
            sys.executable,
            "-u",
            "-m",
            "emotion_clips",
            "build",
            "--input",
            str(d / "input" / st["name"]),
            "--out",
            str(out),
            "--moments",
            str(d / "moments.json"),
            "--redo",
            "-v",
            "--language",
            opts.get("language", "hi"),
            "--min-word-conf",
            str(opts.get("min_word_conf", 0.6)),
            "--max-overlap",
            str(opts.get("max_overlap", 0.15)),
        ]
        if opts.get("asr") == "whisper":
            cmd += ["--asr", "whisper"]
        else:
            cmd += ["--vosk-model", opts.get("vosk_model") or "vosk-model-hi-0.22"]
        if opts.get("num_speakers"):
            cmd += ["--num-speakers", str(int(opts["num_speakers"]))]
        if opts.get("keep_mixed"):
            cmd += ["--keep-mixed"]
        write_state(jid, stage="building", error=None, phase_done=None)
        record_no_answers(jid, st)
        set_step(jid, "build", BUILD_STEPS, 0, "first run downloads the speech models")
        log_line(jid, "Building clips from " + ", ".join(hhmmss(t) for t in moments))
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        proc = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            bufsize=1,
        )
        write_state(jid, pid=proc.pid)
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.rstrip()
            if not line:
                continue
            log_line(jid, line)
            follow_builder(jid, line)
        code = proc.wait()
        if code != 0:
            raise RuntimeError(f"builder exited with code {code} (see the log)")
        set_step(jid, "build", BUILD_STEPS, 6, "", pct=100)
        write_state(jid, stage="built", progress="", built_at=time.time(), pid=None, phase_done=time.time())
    except Exception as e:
        write_state(jid, stage="error", progress="", error=f"Build failed: {e}", pid=None)
        log_line(jid, f"ERROR: {e}")


def record_no_answers(jid: str, st: dict) -> None:
    """Moments answered "not a laugh" go to the database too (the Yes answers are recorded by
    the build itself), so calibration can learn from both."""
    p = JOBS / jid / "marks.json"
    marks = json.loads(p.read_text()) if p.exists() else {}
    no = {int(cid) / 100: False for cid, v in marks.items() if v == "n" and cid.isdigit()}
    if not no:
        return
    try:
        from emotion_clips.db import session_scope
        from emotion_clips.db.ingest import record_marks
        from emotion_clips.db.repo import add_source

        with session_scope() as s:
            src, _ = add_source(s, JOBS / jid / "input" / st["name"])
            record_marks(s, src, no, "laugh", os.environ.get("USER"))
        log_line(jid, f"database: {len(no)} 'not a laugh' answers saved")
    except Exception as e:
        log_line(jid, f"database: could not save answers ({e})")


def follow_builder(jid: str, line: str) -> None:
    """Map the builder's log lines to steps (and a percentage while cutting clips)."""
    if "step: laughter" in line:
        set_step(jid, "build", BUILD_STEPS, 1)
    elif "step: diarization" in line:
        m = re.search(r"part (\d+)/(\d+) \(([^)]*)\)", line)
        if m:
            k, n = int(m.group(1)), int(m.group(2))
            set_step(
                jid, "build", BUILD_STEPS, 2, f"part {k} of {n} ({m.group(3)})", pct=round(100 * (k - 1) / n)
            )
        else:
            set_step(jid, "build", BUILD_STEPS, 2, line.split("step: diarization", 1)[1].strip(" ()"))
    elif "step: voices" in line:
        set_step(jid, "build", BUILD_STEPS, 3, line.split("step: voices", 1)[1].strip(" ()"))
    elif "Loading Vosk" in line or "Loading faster-whisper" in line:
        set_step(jid, "build", BUILD_STEPS, 4, "first time downloads the model")
    elif "step: clip" in line:
        m = re.search(r"step: clip (\d+)/(\d+) at (\S+)", line)
        if m:
            k, n = int(m.group(1)), int(m.group(2))
            set_step(
                jid,
                "build",
                BUILD_STEPS,
                5,
                f"laugh {k} of {n} (at {m.group(3)})",
                pct=round(100 * (k - 1) / n),
            )
    elif "Done. Totals" in line:
        set_step(jid, "build", BUILD_STEPS, 6, "writing the results")


def clips(jid: str) -> dict:
    d = job_dir(jid)
    meta = d / "out" / "metadata.jsonl"
    edits = json.loads((d / "edits.json").read_text()) if (d / "edits.json").exists() else {}
    rows = []
    if meta.exists():
        for line in meta.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            e = edits.get(r["id"], {})
            lg = (r.get("laughs") or [{}])[0]
            at = lg.get("marked_at") or ((r.get("source_start") or 0) + (lg.get("start") or 0))
            rows.append(
                {
                    "id": r["id"],
                    "speaker": r.get("speaker"),
                    "speaker_name": r.get("speaker_name") or "",
                    "start": r.get("source_start"),
                    "end": r.get("source_end"),
                    "time": hhmmss(at),
                    "duration": r.get("duration"),
                    "tagged": e.get("tagged", r["tagged"]),
                    "original_tagged": r["tagged"],
                    "tagged_detailed": r.get("tagged_detailed"),
                    "laugh_types": r.get("laugh_types", ""),
                    "confidence": r.get("asr_confidence"),
                    "keep": e.get("keep", True),
                    "laughing": bool(r.get("laugh_count")),
                    "audio": f"/media/{jid}/out/{r['clip']}",
                }
            )
    skipped = [ln.split("] ", 1)[-1].strip() for ln in log_tail(jid, 400) if "skipped -" in ln]
    return {"clips": rows, "skipped": skipped}


def export_zip(jid: str) -> tuple[bytes, str]:
    d = job_dir(jid)
    st = read_state(jid)
    meta = d / "out" / "metadata.jsonl"
    if not meta.exists():
        raise FileNotFoundError("Build clips first")
    edits = json.loads((d / "edits.json").read_text()) if (d / "edits.json").exists() else {}
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(st["name"]).stem) or "audio"
    buf = io.BytesIO()
    kept = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for line in meta.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            e = edits.get(r["id"], {})
            if not e.get("keep", True):
                continue
            if "tagged" in e and e["tagged"] != r["tagged"]:
                r["tagged"] = e["tagged"].strip()
                r["transcript"] = re.sub(r"\s+", " ", TAG_RE.sub(" ", r["tagged"])).strip()
                r["edited"] = True
            z.write(d / "out" / r["clip"], r["clip"])
            z.writestr(f"transcripts/{r['id']}.txt", r["transcript"] + "\n")
            z.writestr(f"tagged/{r['id']}.txt", r["tagged"] + "\n")
            kept.append(r)
        z.writestr("metadata.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept))
        s = io.StringIO()
        w = csv.writer(s, delimiter="|")
        w.writerow(
            [
                "id",
                "clip",
                "speaker",
                "transcript",
                "tagged",
                "duration",
                "source_file",
                "source_start",
                "source_end",
            ]
        )
        for r in kept:
            w.writerow(
                [
                    r["id"],
                    r["clip"],
                    r["speaker"],
                    r["transcript"],
                    r["tagged"],
                    r["duration"],
                    r["source_file"],
                    r["source_start"],
                    r["source_end"],
                ]
            )
        z.writestr("metadata.csv", s.getvalue())
        reg = d / "out" / "speakers" / "registry.json"
        if reg.exists():
            z.write(reg, "speakers/registry.json")
        z.writestr(
            "README.txt",
            f"Laughing-speech clips from {st['name']}\n"
            f"{sum(1 for r in kept if r.get('laugh_count'))} laughing clips, "
            f"{sum(1 for r in kept if not r.get('laugh_count'))} neutral\n"
            "tagged/ uses <laugh> where a laugh starts; metadata.jsonl has tagged_detailed with "
            "<laughing>...</laughing> around words spoken while laughing.\n",
        )
    return buf.getvalue(), f"{stem}_laugh_clips.zip"


def A_SCAN_STEPS():
    return SCAN_STEPS


def A_BUILD_STEPS():
    return BUILD_STEPS


def create_app():
    from flask import Flask, abort, jsonify, request, send_file, send_from_directory
    from werkzeug.utils import secure_filename

    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 4 * 1024**3  # 4 GB uploads

    @app.get("/")
    def index():
        return PAGE

    @app.get("/favicon.ico")
    def favicon():
        return ("", 204)

    @app.post("/api/upload")
    def upload():
        f = request.files.get("file")
        if not f or not f.filename:
            return jsonify(error="Choose an audio file"), 400
        name = secure_filename(f.filename) or "audio"
        jid = uuid.uuid4().hex[:12]
        d = JOBS / jid
        (d / "input").mkdir(parents=True)
        f.save(d / "input" / name)
        write_state(
            jid,
            id=jid,
            name=name,
            stage="uploaded",
            created=time.time(),
            size_mb=round((d / "input" / name).stat().st_size / 1e6, 1),
        )
        log_line(jid, f"Uploaded {name}")
        return jsonify(read_state(jid))

    @app.get("/api/jobs")
    def jobs():
        out = []
        for d in sorted(JOBS.glob("*/job.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
            try:
                out.append(json.loads(d.read_text()))
            except json.JSONDecodeError:
                pass
        return jsonify(out)

    @app.get("/api/jobs/<jid>")
    def job(jid):
        try:
            st = read_state(jid)
        except KeyError:
            abort(404)
        st["log"] = log_tail(jid, 40)
        return jsonify(st)

    def start(jid, target, *a):
        t = _running.get(jid)
        if t and t.is_alive():
            return False
        t = threading.Thread(target=target, args=(jid, *a), daemon=True)
        _running[jid] = t
        t.start()
        return True

    @app.post("/api/jobs/<jid>/scan")
    def scan(jid):
        try:
            job_dir(jid)
        except KeyError:
            abort(404)
        t = _running.get(jid)
        if t and t.is_alive():
            return jsonify(error="Already working on this file", busy=True), 409
        write_state(
            jid,
            stage="scanning",
            phase="scan",
            steps=A_SCAN_STEPS(),
            step=0,
            pct=None,
            detail="starting",
            phase_started=time.time(),
            step_started=time.time(),
            phase_done=None,
            error=None,
        )
        start(jid, run_scan)
        return jsonify(ok=True)

    @app.get("/api/jobs/<jid>/candidates")
    def cands(jid):
        try:
            job_dir(jid)
        except KeyError:
            abort(404)
        thr = float(request.args.get("threshold", 0.08))
        ml = float(request.args.get("min_laugh", 0.1))
        if (
            read_state(jid).get("stage") not in ("scanned", "building", "built", "error")
            or not (JOBS / jid / "laugh.npy").exists()
        ):
            return jsonify(error="Find laughs first"), 409
        write_state(jid, threshold=thr, min_laugh=ml)
        return jsonify(candidates(jid, thr, ml))

    @app.post("/api/jobs/<jid>/marks")
    def marks(jid):
        try:
            job_dir(jid)
        except KeyError:
            abort(404)
        (JOBS / jid / "marks.json").write_text(json.dumps(request.get_json(force=True) or {}))
        return jsonify(ok=True)

    @app.get("/api/jobs/<jid>/marks")
    def get_marks(jid):
        p = job_dir(jid) / "marks.json"
        return jsonify(json.loads(p.read_text()) if p.exists() else {})

    @app.post("/api/jobs/<jid>/build")
    def build(jid):
        try:
            job_dir(jid)
        except KeyError:
            abort(404)
        opts = request.get_json(force=True) or {}
        if not opts.get("moments"):
            return jsonify(error="Mark at least one laugh first"), 400
        t = _running.get(jid)
        if t and t.is_alive():
            return jsonify(error="Already working on this file", busy=True), 409
        write_state(
            jid,
            stage="building",
            phase="build",
            steps=A_BUILD_STEPS(),
            step=0,
            pct=None,
            detail="starting",
            phase_started=time.time(),
            step_started=time.time(),
            phase_done=None,
            error=None,
        )
        start(jid, run_build, opts)
        return jsonify(ok=True)

    @app.get("/api/jobs/<jid>/clips")
    def get_clips(jid):
        try:
            return jsonify(clips(jid))
        except KeyError:
            abort(404)

    @app.post("/api/jobs/<jid>/edits")
    def edits(jid):
        try:
            d = job_dir(jid)
        except KeyError:
            abort(404)
        body = request.get_json(force=True) or {}
        p = d / "edits.json"
        cur = json.loads(p.read_text()) if p.exists() else {}
        for cid, e in body.items():
            cur.setdefault(cid, {}).update({k: v for k, v in e.items() if k in ("keep", "tagged")})
        p.write_text(json.dumps(cur, ensure_ascii=False, indent=1))
        try:
            from emotion_clips.db import session_scope
            from emotion_clips.db.ingest import apply_edits

            with session_scope() as s:
                apply_edits(s, body, os.environ.get("USER"))
        except Exception as e:
            log_line(jid, f"database: could not save edits ({e})")
        return jsonify(ok=True)

    @app.get("/api/stats")
    def stats():
        from emotion_clips.db import session_scope
        from emotion_clips.db.repo import dataset_summary

        with session_scope() as s:
            return jsonify(dataset_summary(s, request.args.get("project")))

    @app.get("/api/jobs/<jid>/export")
    def export(jid):
        try:
            data, name = export_zip(jid)
        except KeyError:
            abort(404)
        except FileNotFoundError as e:
            return jsonify(error=str(e)), 409
        return send_file(io.BytesIO(data), mimetype="application/zip", as_attachment=True, download_name=name)

    @app.get("/media/<jid>/<path:sub>")
    def media(jid, sub):
        try:
            d = job_dir(jid)
        except KeyError:
            abort(404)
        if not (sub.startswith("snippets/") or sub.startswith("out/")):
            abort(404)
        return send_from_directory(d, sub)

    return app


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="127.0.0.1")
    args = p.parse_args()
    JOBS.mkdir(parents=True, exist_ok=True)
    load_env_token()
    app = create_app()
    print(f"Emotion Clip Studio on http://{args.host}:{args.port}  (Ctrl+C to stop)", flush=True)
    app.run(host=args.host, port=args.port, debug=False, threaded=True)
