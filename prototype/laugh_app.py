#!/usr/bin/env python3
"""
Laugh Clip Studio - a local web app for the whole flow:

  1. Upload an audio file
  2. Find laughs (set the threshold; change it and the list updates instantly)
  3. Listen to each candidate, mark Laugh / Not a laugh
  4. Build clips from the marked laughs (speaker detection + Vosk Hindi transcription + <laugh> tags)
  5. Fix any transcript text, untick clips you don't want
  6. Export a ZIP: clips, transcripts, tagged text, metadata

  .venv-laugh/bin/python scripts/laugh_app.py            # then open http://127.0.0.1:8765
  scripts/laugh_runner.sh app                             # same, in the background, opens the browser

Everything stays on this Mac (data/laugh-app/). The server only listens on 127.0.0.1.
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

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

APP_DIR = ROOT / "data" / "laugh-app"
JOBS = APP_DIR / "jobs"
SNIP_SR = 16000
FPS = 100
TAG_RE = re.compile(r"</?laugh(?:ing)?>")

_detector = None
_detector_lock = threading.Lock()
_jobs_lock = threading.Lock()
_running: dict[str, threading.Thread] = {}


# ------------------------------------------------------------------ helpers

def hhmmss(t: float) -> str:
    t = int(t)
    return f"{t // 3600:d}:{t % 3600 // 60:02d}:{t % 60:02d}"


def load_env_token() -> None:
    """Same places the runner looks: HF_TOKEN in .env or workspace/.env."""
    if os.environ.get("HF_TOKEN"):
        return
    for f in (ROOT / ".env", ROOT / "workspace" / ".env"):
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
        except json.JSONDecodeError:   # never expected with atomic writes, but don't crash the page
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
        os.replace(tmp, p)   # atomic: readers never see a half-written file
        return st


def log_line(jid: str, msg: str) -> None:
    with open(JOBS / jid / "log.txt", "a", encoding="utf-8") as f:
        msg = msg.rstrip()
        f.write((msg if re.match(r"\[\d\d:\d\d:\d\d\]", msg) else f"[{time.strftime('%H:%M:%S')}] {msg}") + "\n")


def log_tail(jid: str, n: int = 60) -> list[str]:
    p = JOBS / jid / "log.txt"
    if not p.exists():
        return []
    return p.read_text(encoding="utf-8", errors="ignore").splitlines()[-n:]


SCAN_STEPS = ["Read the audio", "Make a listening copy", "Load the laughter detector", "Listen for laughter"]
BUILD_STEPS = ["Start and load models", "Listen for laughter", "Find who speaks when", "Match voices",
               "Load the transcriber", "Cut and transcribe clips", "Finish"]


def set_step(jid: str, phase: str, steps: list[str], idx: int, detail: str = "", pct: float | None = None) -> None:
    st = read_state(jid)
    now = time.time()
    upd = {"phase": phase, "steps": steps, "step": idx, "detail": detail, "pct": pct,
           "progress": f"{steps[idx]}{' - ' + detail if detail else ''}"}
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
            from build_laugh_dataset import SoundDetector
            from laugh_speakers import pick_device
            _detector = SoundDetector(pick_device("auto"))
        return _detector


# --------------------------------------------------------------------- scan

def run_scan(jid: str) -> None:
    d = JOBS / jid
    try:
        st = read_state(jid)
        from laugh_speakers import load_audio
        from build_laugh_dataset import resample
        import soundfile as sf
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
        write_state(jid, stage="scanned", progress="", pct=100, phase_done=time.time(),
                    peak=round(float(lp.max()) if lp.size else 0.0, 3))
        log_line(jid, f"Done. Strongest laughter score {float(lp.max()):.3f}")
    except Exception as e:   # noqa: BLE001
        write_state(jid, stage="error", progress="", error=f"Scan failed: {e}")
        log_line(jid, f"ERROR: {e}")


def frame_probs_with_progress(jid: str, det, y: np.ndarray, sr: int, dur: float) -> dict:
    """Same as SoundDetector.frame_probs, chunk by chunk, reporting a percentage."""
    from build_laugh_dataset import SED_CHUNK_S, SED_HOP, SED_SR, resample
    y32 = resample(y, sr, SED_SR)
    step = SED_CHUNK_S * SED_SR
    n = max(1, -(-len(y32) // step))
    parts = []
    for k, i in enumerate(range(0, len(y32), step)):
        set_step(jid, "scan", SCAN_STEPS, 3, f"{min(dur, k * SED_CHUNK_S) / 60:.0f} of {dur / 60:.0f} min done",
                 pct=round(100 * k / n))
        seg = y32[i:i + step]
        frames = max(1, len(seg) // SED_HOP)
        if len(seg) < SED_SR:
            seg = np.pad(seg, (0, SED_SR - len(seg)))
        parts.append(det.sed.inference(seg[None, :])[0][:frames])
    fw = np.concatenate(parts) if parts else np.zeros((0, 527), dtype=np.float32)
    return {"laugh": fw[:, det.laugh].max(axis=1), "music": fw[:, det.music].max(axis=1),
            "crowd": fw[:, det.crowd].max(axis=1)}


def candidates(jid: str, threshold: float, min_laugh: float, limit: int = 150) -> dict:
    d = job_dir(jid)
    from laugh_speakers import detect_laughs
    import soundfile as sf
    lp = np.load(d / "laugh.npy")
    music = np.load(d / "music.npy")
    crowd = np.load(d / "crowd.npy")
    regs = detect_laughs(lp, threshold, min_laugh, 0.3)
    below = False
    if not regs:   # nothing over the threshold: offer the strongest moments anyway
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
            seg = lp[s * FPS:(s + 1) * FPS]
            pk = s + int(np.argmax(seg)) / FPS
            regs.append({"start": round(pk - 0.2, 2), "end": round(pk + 0.3, 2), "peak": round(float(seg.max()), 3)})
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
            y, _ = sf.read(str(d / "audio16k.wav"), start=int(a * SNIP_SR), stop=int(b * SNIP_SR), dtype="float32")
            sf.write(snip, y, SNIP_SR, subtype="PCM_16")
        out.append({"id": cid, "t": round(t_peak, 2), "time": hhmmss(t_peak), "start": r["start"], "end": r["end"],
                    "peak": r["peak"], "offset": round(t_peak - a, 1),
                    "music": round(float(music[f0:f1].mean()) if f1 > f0 else 0.0, 3),
                    "crowd": round(float(crowd[f0:f1].mean()) if f1 > f0 else 0.0, 3),
                    "snippet": f"/media/{jid}/snippets/{cid}.wav"})
    return {"candidates": out, "below_threshold": below, "threshold": threshold}


# -------------------------------------------------------------------- build

def run_build(jid: str, opts: dict) -> None:
    d = JOBS / jid
    try:
        st = read_state(jid)
        moments = [float(t) for t in opts.get("moments", [])]
        if not moments:
            raise ValueError("No laughs marked")
        (d / "moments.json").write_text(json.dumps({"file": st["name"], "laughs": [f"{t:.2f}" for t in moments]}))
        out = d / "out"
        if out.exists():   # each build starts clean
            import shutil
            shutil.rmtree(out)
        builder = os.environ.get("LAUGH_APP_BUILDER") or str(HERE / "laugh_speakers.py")
        cmd = [sys.executable, "-u", builder, "--input", str(d / "input" / st["name"]),
               "--out", str(out), "--moments", str(d / "moments.json"), "--redo", "-v",
               "--language", opts.get("language", "hi"),
               "--min-word-conf", str(opts.get("min_word_conf", 0.6)),
               "--max-overlap", str(opts.get("max_overlap", 0.15))]
        if opts.get("asr") == "whisper":
            cmd += ["--asr", "whisper"]
        else:
            cmd += ["--vosk-model", opts.get("vosk_model") or "vosk-model-hi-0.22"]
        if opts.get("num_speakers"):
            cmd += ["--num-speakers", str(int(opts["num_speakers"]))]
        if opts.get("keep_mixed"):
            cmd += ["--keep-mixed"]
        write_state(jid, stage="building", error=None, phase_done=None)
        set_step(jid, "build", BUILD_STEPS, 0, "first run downloads the speech models")
        log_line(jid, "Building clips from " + ", ".join(hhmmss(t) for t in moments))
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, env=env, bufsize=1)
        write_state(jid, pid=proc.pid)
        for line in proc.stdout:   # type: ignore[union-attr]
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
    except Exception as e:   # noqa: BLE001
        write_state(jid, stage="error", progress="", error=f"Build failed: {e}", pid=None)
        log_line(jid, f"ERROR: {e}")


def follow_builder(jid: str, line: str) -> None:
    """Map the builder's log lines to steps (and a percentage while cutting clips)."""
    if "step: laughter" in line:
        set_step(jid, "build", BUILD_STEPS, 1)
    elif "step: diarization" in line:
        m = re.search(r"part (\d+)/(\d+) \(([^)]*)\)", line)
        if m:
            k, n = int(m.group(1)), int(m.group(2))
            set_step(jid, "build", BUILD_STEPS, 2, f"part {k} of {n} ({m.group(3)})", pct=round(100 * (k - 1) / n))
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
            set_step(jid, "build", BUILD_STEPS, 5, f"laugh {k} of {n} (at {m.group(3)})", pct=round(100 * (k - 1) / n))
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
            rows.append({"id": r["id"], "speaker": r.get("speaker"), "speaker_name": r.get("speaker_name") or "",
                         "start": r.get("source_start"), "end": r.get("source_end"),
                         "time": hhmmss(at), "duration": r.get("duration"),
                         "tagged": e.get("tagged", r["tagged"]), "original_tagged": r["tagged"],
                         "tagged_detailed": r.get("tagged_detailed"), "laugh_types": r.get("laugh_types", ""),
                         "confidence": r.get("asr_confidence"), "keep": e.get("keep", True),
                         "laughing": bool(r.get("laugh_count")),
                         "audio": f"/media/{jid}/out/{r['clip']}"})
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
        w.writerow(["id", "clip", "speaker", "transcript", "tagged", "duration", "source_file", "source_start", "source_end"])
        for r in kept:
            w.writerow([r["id"], r["clip"], r["speaker"], r["transcript"], r["tagged"], r["duration"],
                        r["source_file"], r["source_start"], r["source_end"]])
        z.writestr("metadata.csv", s.getvalue())
        reg = d / "out" / "speakers" / "registry.json"
        if reg.exists():
            z.write(reg, "speakers/registry.json")
        z.writestr("README.txt", f"Laughing-speech clips from {st['name']}\n"
                                 f"{sum(1 for r in kept if r.get('laugh_count'))} laughing clips, "
                                 f"{sum(1 for r in kept if not r.get('laugh_count'))} neutral\n"
                                 "tagged/ uses <laugh> where a laugh starts; metadata.jsonl has tagged_detailed with "
                                 "<laughing>...</laughing> around words spoken while laughing.\n")
    return buf.getvalue(), f"{stem}_laugh_clips.zip"


# ---------------------------------------------------------------------- web

def A_SCAN_STEPS():
    return SCAN_STEPS


def A_BUILD_STEPS():
    return BUILD_STEPS


def create_app():
    from flask import Flask, abort, jsonify, request, send_file, send_from_directory
    from werkzeug.utils import secure_filename

    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 ** 3   # 4 GB uploads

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
        write_state(jid, id=jid, name=name, stage="uploaded", created=time.time(),
                    size_mb=round((d / "input" / name).stat().st_size / 1e6, 1))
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
        write_state(jid, stage="scanning", phase="scan", steps=A_SCAN_STEPS(), step=0, pct=None,
                    detail="starting", phase_started=time.time(), step_started=time.time(), phase_done=None, error=None)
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
        if read_state(jid).get("stage") not in ("scanned", "building", "built", "error") or \
                not (JOBS / jid / "laugh.npy").exists():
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
        write_state(jid, stage="building", phase="build", steps=A_BUILD_STEPS(), step=0, pct=None,
                    detail="starting", phase_started=time.time(), step_started=time.time(), phase_done=None, error=None)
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
        return jsonify(ok=True)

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


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Laugh Clip Studio</title>
<style>
:root{--bg:#0e1311;--panel:#161d1a;--line:#26332c;--ink:#e8efe9;--mute:#93a79c;--acc:#f2c14e;--ok:#3fbf7f;--bad:#d9594c;--soft:#22302a}
*{box-sizing:border-box} [hidden]{display:none!important}
body{margin:0;font:15px/1.5 -apple-system,system-ui,"Segoe UI",sans-serif;background:var(--bg);color:var(--ink)}
header{display:flex;align-items:center;gap:14px;padding:16px 28px;border-bottom:1px solid var(--line);position:sticky;top:0;background:var(--bg);z-index:5}
header h1{font-size:18px;margin:0;letter-spacing:.2px} header .dot{width:10px;height:10px;border-radius:50%;background:var(--acc)}
header .file{color:var(--mute);margin-left:auto;font-size:14px}
main{max-width:980px;margin:0 auto;padding:22px 24px 80px}
.steps{display:flex;gap:8px;margin-bottom:18px;flex-wrap:wrap}
.steps span{padding:4px 12px;border-radius:99px;background:var(--soft);color:var(--mute);font-size:13px}
.steps span.on{background:var(--acc);color:#1b1b1b;font-weight:600} .steps span.done{color:var(--ok)}
section{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin-bottom:16px}
section h2{font-size:16px;margin:0 0 10px} .hint{color:var(--mute);font-size:13px}
.drop{border:2px dashed #35463d;border-radius:12px;padding:34px;text-align:center;cursor:pointer;color:var(--mute)}
.drop.hover{border-color:var(--acc);color:var(--ink)}
button{background:var(--soft);color:var(--ink);border:1px solid #35463d;border-radius:8px;padding:8px 14px;cursor:pointer;font:inherit}
button.primary{background:var(--acc);color:#1b1b1b;border:0;font-weight:600}
button:disabled{opacity:.45;cursor:default}
.row{display:flex;gap:12px;align-items:center;flex-wrap:wrap}
label.f{display:flex;flex-direction:column;gap:4px;font-size:13px;color:var(--mute)}
input[type=number],select{background:#0e1311;color:var(--ink);border:1px solid #35463d;border-radius:8px;padding:7px 10px;font:inherit;width:120px}
select#asr{width:230px}
input[type=range]{width:220px;accent-color:var(--acc)}
.progress{display:flex;align-items:center;gap:10px;color:var(--acc);margin-top:10px}
.spin{width:14px;height:14px;border:2px solid var(--acc);border-right-color:transparent;border-radius:50%;animation:s 0.8s linear infinite}
@keyframes s{to{transform:rotate(360deg)}}
.err{color:var(--bad);margin-top:8px}
.cand,.clip{background:#121916;border:2px solid var(--line);border-radius:10px;padding:10px 14px;margin:10px 0}
.cand.focus,.clip.focus{border-color:#5f8f75} .cand.y{border-color:var(--ok)} .cand.n{border-color:var(--bad);opacity:.55}
.clip.off{opacity:.45;border-style:dashed}
.meta{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap;font-size:13px;color:var(--mute)}
.meta .t{font-size:17px;color:var(--ink);font-weight:600} .pill{background:var(--acc);color:#1b1b1b;border-radius:4px;padding:0 6px;font-size:12px}
.spk{background:#2b3f35;color:#bfe8cf;border-radius:4px;padding:0 6px;font-size:12px}
audio{width:100%;margin:6px 0}
.yn{display:flex;gap:8px} .cand.y .yes{background:#2f7d55} .cand.n .no{background:#9b3a32}
.tagged{width:100%;min-height:54px;background:#0e1311;color:var(--ink);border:1px solid #35463d;border-radius:8px;padding:8px 10px;font-family:inherit;font-size:17px;line-height:1.6;resize:vertical}
.taglegend{font-size:12px;color:var(--mute)} code{background:#0e1311;padding:0 4px;border-radius:4px;color:var(--acc)}
details{margin-top:10px} pre{background:#0b0f0d;border:1px solid var(--line);border-radius:8px;padding:10px;max-height:260px;overflow:auto;font-size:12px;color:#b9cbbf;white-space:pre-wrap}
.bar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:8px 0}
.count{color:var(--mute);font-size:13px}
.skipped li{color:var(--mute);font-size:13px}
.recent a{color:var(--acc);cursor:pointer;margin-right:12px;font-size:13px}
.panel{background:#121916;border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-top:12px}
.panel .head{display:flex;justify-content:space-between;align-items:baseline;gap:10px;flex-wrap:wrap}
.panel .head b{color:var(--acc)} .panel .time{color:var(--mute);font-size:13px;font-variant-numeric:tabular-nums}
.stepl{list-style:none;padding:0;margin:10px 0 6px}
.stepl li{display:flex;gap:10px;align-items:center;padding:3px 0;color:var(--mute);font-size:14px}
.stepl li .ic{width:18px;text-align:center}
.stepl li.done{color:#a9d8bc} .stepl li.done .ic{color:var(--ok)}
.stepl li.now{color:var(--ink);font-weight:600} .stepl li .d{font-weight:400;color:var(--mute);font-size:13px}
.stepl li .el{margin-left:auto;color:var(--mute);font-size:12px;font-variant-numeric:tabular-nums}
.pbar{height:8px;background:#0b0f0d;border-radius:99px;overflow:hidden;margin:6px 0}
.pbar i{display:block;height:100%;background:var(--acc);width:0;transition:width .4s}
.pbar.indet i{width:35%;animation:slide 1.2s ease-in-out infinite}
@keyframes slide{0%{margin-left:-35%}100%{margin-left:100%}}
.livelog{background:#0b0f0d;border:1px solid var(--line);border-radius:8px;padding:8px 10px;max-height:150px;overflow:auto;font:12px/1.45 ui-monospace,Menlo,monospace;color:#b9cbbf;white-space:pre-wrap;margin-top:8px}
</style></head><body>
<header><div class="dot"></div><h1>Laugh Clip Studio</h1><div class="file" id="fileLabel"></div></header>
<main>
<div class="steps"><span id="s1">1 Upload</span><span id="s2">2 Find laughs</span><span id="s3">3 Mark</span><span id="s4">4 Build clips</span><span id="s5">5 Export</span></div>

<section id="upSec">
  <h2>1. Upload an audio file</h2>
  <div class="drop" id="drop">Drop an audio file here, or click to choose<br><span class="hint">mp3, m4a, wav, flac, mp4… any length</span></div>
  <input type="file" id="fileIn" accept="audio/*,video/*,.mp3,.m4a,.wav,.flac,.ogg,.opus,.webm,.mp4" hidden>
  <div class="progress" id="upProg" hidden><div class="spin"></div><span id="upTxt">Uploading…</span></div>
  <div class="recent" id="recent"></div>
</section>

<section id="scanSec" hidden>
  <h2>2. Find laughs</h2>
  <div class="row">
    <label class="f">Threshold <span class="row"><input type="range" id="thrR" min="0.01" max="0.6" step="0.01" value="0.08"><input type="number" id="thr" min="0.01" max="0.9" step="0.01" value="0.08"></span></label>
    <label class="f">Min laugh length (s)<input type="number" id="minL" min="0.05" max="2" step="0.05" value="0.1"></label>
    <button class="primary" id="scanBtn">Find laughs</button>
  </div>
  <div class="hint" style="margin-top:6px">Quiet chuckles score 0.05–0.15, clear laughter 0.3+. Change the threshold any time after the scan – the list updates instantly.</div>
  <div class="panel" id="scanPanel" hidden></div>
  <div class="err" id="scanErr"></div>
</section>

<section id="markSec" hidden>
  <h2>3. Listen and mark</h2>
  <div class="bar"><span class="count" id="candCount"></span>
    <button id="allY">Mark all as laugh</button><button id="clearM">Clear marks</button></div>
  <div class="hint">Each clip starts a few seconds before the moment. Keys: <b>Space</b> play · <b>Y</b> laugh · <b>N</b> not a laugh · <b>↓/↑</b> move</div>
  <div id="cands"></div>
</section>

<section id="buildSec" hidden>
  <h2>4. Build clips</h2>
  <div class="row">
    <label class="f">Speakers in the file<select id="nspk"><option value="">Detect</option><option value="1">1 (fastest)</option><option>2</option><option>3</option><option>4</option><option>5</option></select></label>
    <label class="f">Transcriber<select id="asr"><option value="vosk-model-hi-0.22">Vosk Hindi (big, best)</option><option value="vosk-model-small-hi-0.22">Vosk Hindi (small, low memory)</option><option value="whisper">Whisper large-v3-turbo</option></select></label>
    <label class="f">Min word confidence<input type="number" id="conf" min="0" max="1" step="0.05" value="0.5"></label>
    <label class="f">Keep if others laugh too<select id="mixed"><option value="">No</option><option value="1">Yes</option></select></label>
    <button class="primary" id="buildBtn">Build clips from marked laughs</button>
  </div>
  <div class="panel" id="buildPanel" hidden></div>
  <div class="err" id="buildErr"></div>
  <details id="logBox"><summary class="hint">Full log</summary><pre id="log"></pre></details>
</section>

<section id="clipSec" hidden>
  <h2>5. Check the clips and export</h2>
  <div class="bar"><span class="count" id="clipCount"></span><button class="primary" id="exportBtn">Export ZIP</button></div>
  <div class="taglegend">Edit the text if a word is wrong. Keep <code>&lt;laugh&gt;</code> where the laugh starts. Untick a clip to leave it out of the export.</div>
  <div id="clips"></div>
  <div id="skippedBox"></div>
</section>
</main>
<script>
const $=id=>document.getElementById(id);
let job=null, cands=[], marks={}, cur=0, poll=null, editTimer=null, waiting=null;
const api=async(url,opt)=>{const r=await fetch(url,opt);const j=await r.json().catch(()=>({}));if(!r.ok){const e=new Error(j.error||r.statusText);e.busy=!!j.busy;throw e;}return j;};
function steps(n){for(let i=1;i<=5;i++){const e=$("s"+i);e.className=i<n?"done":i===n?"on":"";}}
function show(id,on=true){$(id).hidden=!on;}
function esc(s){return String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));}

// ---------- upload
const drop=$("drop"),fileIn=$("fileIn");
drop.onclick=()=>fileIn.click();
drop.ondragover=e=>{e.preventDefault();drop.classList.add("hover")};
drop.ondragleave=()=>drop.classList.remove("hover");
drop.ondrop=e=>{e.preventDefault();drop.classList.remove("hover");if(e.dataTransfer.files[0])upload(e.dataTransfer.files[0]);};
fileIn.onchange=()=>{if(fileIn.files[0])upload(fileIn.files[0]);};
function upload(f){
  show("upProg");$("upTxt").textContent="Uploading "+f.name+"…";
  const fd=new FormData();fd.append("file",f);
  const x=new XMLHttpRequest();x.open("POST","/api/upload");
  x.upload.onprogress=e=>{if(e.lengthComputable)$("upTxt").textContent=`Uploading ${f.name}… ${Math.round(100*e.loaded/e.total)}%`;};
  x.onload=()=>{show("upProg",false);if(x.status!==200){alert(JSON.parse(x.responseText||"{}").error||"Upload failed");return;}
    openJob(JSON.parse(x.responseText));};
  x.send(fd);
}
async function loadRecent(){
  const js=await api("/api/jobs").catch(()=>[]);
  $("recent").innerHTML=js.length?"<div class='hint' style='margin-top:12px'>Recent files: "+js.slice(0,6).map(j=>`<a data-id="${j.id}">${esc(j.name)}</a>`).join("")+"</div>":"";
  $("recent").querySelectorAll("a").forEach(a=>a.onclick=async()=>openJob(await api("/api/jobs/"+a.dataset.id)));
}
async function openJob(st){
  job=st;$("fileLabel").textContent=st.name+(st.duration?` · ${(st.duration/60).toFixed(1)} min`:"");
  show("scanSec");steps(2);
  if(st.threshold){$("thr").value=st.threshold;$("thrR").value=st.threshold;}
  if(st.min_laugh)$("minL").value=st.min_laugh;
  marks=await api(`/api/jobs/${st.id}/marks`).catch(()=>({}));
  if(["scanned","built","building","error"].includes(st.stage)&&st.peak!==undefined){await loadCands();}
  if(st.stage==="scanning"){waiting="scan";watch();}
  if(st.stage==="building"){waiting="build";watch();}
  if(st.stage==="built"){await loadClips();}
  lastSt=st;renderPanel(Object.assign({},st,{log:[]}));
}

// ---------- scan
$("scanBtn").onclick=async()=>{
  $("scanErr").textContent="";
  try{await api(`/api/jobs/${job.id}/scan`,{method:"POST"});waiting="scan";watch();}
  catch(e){if(e.busy){waiting=job.stage==="building"?"build":"scan";watch();}else $("scanErr").textContent=e.message;}
};
let thrTimer=null;
function thrChanged(v){$("thr").value=v;$("thrR").value=v;clearTimeout(thrTimer);thrTimer=setTimeout(()=>{if(cands.length||job.peak!==undefined)loadCands();},250);}
$("thrR").oninput=e=>thrChanged(e.target.value);$("thr").onchange=e=>thrChanged(e.target.value);$("minL").onchange=()=>loadCands();
async function loadCands(){
  try{
    const r=await api(`/api/jobs/${job.id}/candidates?threshold=${$("thr").value}&min_laugh=${$("minL").value}`);
    cands=r.candidates;show("markSec");show("buildSec");steps(3);
    $("candCount").innerHTML=(r.below_threshold?`<b style="color:var(--acc)">Nothing scores over ${r.threshold}.</b> Showing the ${cands.length} strongest moments instead. `:`${cands.length} moments over ${r.threshold}. `)+
      (job.peak!==undefined?`Strongest score in the file: ${job.peak}.`:"");
    renderCands();
  }catch(e){$("scanErr").textContent=e.message;}
}
function renderCands(){
  $("cands").innerHTML=cands.map((c,i)=>`<div class="cand" data-i="${i}">
   <div class="meta"><span class="t">${c.time}</span><span class="pill">score ${c.peak.toFixed(3)}</span>
   <span>laugh ~${c.offset}s into the clip</span>${c.music>0.3?'<span>music in background</span>':''}${c.crowd>0.2?'<span>crowd / audience?</span>':''}</div>
   <audio controls preload="none" src="${c.snippet}"></audio>
   <div class="yn"><button class="yes">Laugh (Y)</button><button class="no">Not a laugh (N)</button></div></div>`).join("");
  document.querySelectorAll(".cand").forEach(el=>{const i=+el.dataset.i;
    el.querySelector(".yes").onclick=()=>mark(i,"y");el.querySelector(".no").onclick=()=>mark(i,"n");
    el.querySelector("audio").onplay=()=>{document.querySelectorAll(".cand audio").forEach((a,j)=>{if(j!==i)a.pause()});focus(i,false);};});
  paintMarks();if(cands.length)focus(Math.min(cur,cands.length-1),false);
}
function paintMarks(){let y=0;document.querySelectorAll(".cand").forEach(el=>{const m=marks[cands[+el.dataset.i].id];el.classList.toggle("y",m==="y");el.classList.toggle("n",m==="n");});
  y=cands.filter(c=>marks[c.id]==="y").length;$("buildBtn").textContent=`Build clips from ${y} marked laugh${y===1?"":"s"}`;$("buildBtn").disabled=!y;}
function saveMarks(){paintMarks();api(`/api/jobs/${job.id}/marks`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(marks)}).catch(()=>{});}
function mark(i,v){marks[cands[i].id]=v;saveMarks();}
function focus(i,scroll=true){const els=document.querySelectorAll(".cand");if(!els.length)return;cur=Math.max(0,Math.min(els.length-1,i));
  els.forEach(e=>e.classList.remove("focus"));els[cur].classList.add("focus");if(scroll)els[cur].scrollIntoView({block:"center",behavior:"smooth"});}
$("allY").onclick=()=>{cands.forEach(c=>marks[c.id]="y");saveMarks();};
$("clearM").onclick=()=>{cands.forEach(c=>delete marks[c.id]);saveMarks();};
document.addEventListener("keydown",e=>{
  if(["INPUT","TEXTAREA","SELECT"].includes(e.target.tagName)||$("markSec").hidden)return;
  const els=document.querySelectorAll(".cand");if(!els.length)return;const a=els[cur].querySelector("audio");
  if(e.key===" "){e.preventDefault();a.paused?a.play():a.pause();}
  else if(e.key==="y"||e.key==="Y"){mark(cur,"y");a.pause();focus(cur+1);}
  else if(e.key==="n"||e.key==="N"){mark(cur,"n");a.pause();focus(cur+1);}
  else if(e.key==="ArrowDown"||e.key==="j"){e.preventDefault();focus(cur+1);}
  else if(e.key==="ArrowUp"){e.preventDefault();focus(cur-1);}
});

// ---------- build
$("buildBtn").onclick=async()=>{
  $("buildErr").textContent="";
  const moments=cands.filter(c=>marks[c.id]==="y").map(c=>c.t);
  const asr=$("asr").value;
  const body={moments,num_speakers:$("nspk").value||null,asr:asr==="whisper"?"whisper":"vosk",vosk_model:asr==="whisper"?null:asr,
    min_word_conf:+$("conf").value,keep_mixed:!!$("mixed").value};
  try{await api(`/api/jobs/${job.id}/build`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});steps(4);waiting="build";show("clipSec",false);watch();}
  catch(e){if(e.busy){waiting="build";watch();}else $("buildErr").textContent=e.message;}
};

// ---------- progress polling
let lastSt=null, clockT=null;
function watch(){clearInterval(poll);poll=setInterval(tick,1000);tick();clearInterval(clockT);clockT=setInterval(()=>{if(lastSt)renderPanel(lastSt);},1000);}
function dur(sec){sec=Math.max(0,Math.round(sec));const m=Math.floor(sec/60),s=sec%60;return m?`${m}m ${String(s).padStart(2,"0")}s`:`${s}s`;}
function renderPanel(st){
  const busy=st.stage==="scanning"||st.stage==="building";
  const which=st.phase==="build"?"buildPanel":"scanPanel", other=which==="buildPanel"?"scanPanel":"buildPanel";
  show(other,false);
  if(!st.steps||!st.phase){show(which,false);return;}
  show(which,busy||st.stage==="error"||!!st.phase_done);
  const now=Date.now()/1000, start=st.phase_started||now, end=st.phase_done||now;
  const failed=st.stage==="error";
  const title=failed?"Stopped with an error":(st.phase_done?(st.phase==="build"?"Clips ready":"Scan finished"):(st.phase==="build"?"Building clips…":"Finding laughs…"));
  let html=`<div class="head"><b>${title}</b><span class="time">${busy?"running for ":"took "}${dur(end-start)}</span></div><ul class="stepl">`;
  st.steps.forEach((name,i)=>{
    const done=st.phase_done?true:i<st.step, now_=!st.phase_done&&i===st.step;
    const ic=failed&&now_?"✕":done?"✓":now_?'<span class="spin" style="display:inline-block;width:12px;height:12px"></span>':"·";
    html+=`<li class="${done?"done":now_?"now":""}"><span class="ic">${ic}</span><span>${esc(name)}${now_&&st.detail?` <span class="d">– ${esc(st.detail)}</span>`:""}</span>${now_&&!failed?`<span class="el">${dur(now-(st.step_started||now))}</span>`:""}</li>`;});
  html+="</ul>";
  if(busy){const p=st.pct;html+=`<div class="pbar${p==null?" indet":""}"><i style="width:${p==null?35:p}%"></i></div>${p!=null?`<div class="time">${p}%</div>`:""}`;}
  const tail=(st.log||[]).slice(-8).join("\n");
  if(busy&&tail)html+=`<div class="livelog">${esc(tail)}</div>`;
  $(which).innerHTML=html;
  const ll=$(which).querySelector(".livelog");if(ll)ll.scrollTop=ll.scrollHeight;
}
async function tick(){
  const st=await api("/api/jobs/"+job.id).catch(()=>null);if(!st)return;
  const prevStage=job.stage;job=Object.assign(job,st);
  $("fileLabel").textContent=st.name+(st.duration?` · ${(st.duration/60).toFixed(1)} min`:"");
  $("log").textContent=(st.log||[]).join("\n");
  const scanning=st.stage==="scanning",building=st.stage==="building";
  lastSt=st;renderPanel(st);
  $("scanBtn").disabled=scanning||building;$("buildBtn").disabled=building||scanning;
  document.title=(scanning||building)?`${st.pct!=null?st.pct+"% · ":""}${st.progress||"Working"} – Laugh Clip Studio`:"Laugh Clip Studio";
  if(st.stage==="error"){clearInterval(poll);((waiting==="build"||prevStage==="building")?$("buildErr"):$("scanErr")).textContent=st.error||"Something went wrong – see the log";$("logBox").open=true;waiting=null;}
  if(st.stage==="scanned"&&(waiting==="scan"||prevStage==="scanning")){clearInterval(poll);waiting=null;loadCands();}
  if(st.stage==="built"&&(waiting==="build"||prevStage==="building")){clearInterval(poll);waiting=null;loadClips();}
  const finished=st.stage==="error"||(waiting==="scan"&&st.stage==="scanned")||(waiting==="build"&&st.stage==="built")||(!waiting&&!scanning&&!building);
  if(finished&&!scanning&&!building){clearInterval(poll);clearInterval(clockT);}
}

// ---------- clips + export
async function loadClips(){
  const r=await api(`/api/jobs/${job.id}/clips`);show("clipSec");steps(5);
  const clips=r.clips;
  const laughs=clips.filter(c=>c.laughing).length;
  $("clipCount").textContent=clips.length?`${laughs} laughing clip${laughs===1?"":"s"}${clips.length>laughs?`, ${clips.length-laughs} neutral`:""}`:"No clips were made – see why below";
  $("clips").innerHTML=clips.map(c=>`<div class="clip${c.keep?"":" off"}" data-id="${c.id}">
   <div class="meta"><label><input type="checkbox" class="keep" ${c.keep?"checked":""}> keep</label>
   <span class="t">${c.time}</span><span class="spk">${esc(c.speaker)}${c.speaker_name?" · "+esc(c.speaker_name):""}</span>
   <span>${c.duration}s</span><span>${esc((c.laugh_types||"").replace("speech_laugh","laughing while talking"))}</span>
   ${c.confidence!=null?`<span>word confidence ${c.confidence}</span>`:""}</div>
   <audio controls preload="none" src="${c.audio}"></audio>
   <textarea class="tagged" lang="hi">${esc(c.tagged)}</textarea></div>`).join("");
  document.querySelectorAll(".clip").forEach(el=>{const id=el.dataset.id;
    el.querySelector(".keep").onchange=e=>{el.classList.toggle("off",!e.target.checked);sendEdit(id,{keep:e.target.checked});};
    el.querySelector(".tagged").oninput=e=>{clearTimeout(editTimer);editTimer=setTimeout(()=>sendEdit(id,{tagged:e.target.value}),400);};});
  $("skippedBox").innerHTML=r.skipped.length?`<details open><summary class="hint">${r.skipped.length} marked moment(s) not turned into clips</summary><ul class="skipped">${r.skipped.map(s=>`<li>${esc(s)}</li>`).join("")}</ul></details>`:"";
}
function sendEdit(id,e){api(`/api/jobs/${job.id}/edits`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({[id]:e})}).catch(()=>{});}
$("exportBtn").onclick=async()=>{clearTimeout(editTimer);
  document.querySelectorAll(".clip").forEach(el=>sendEdit(el.dataset.id,{tagged:el.querySelector(".tagged").value,keep:el.querySelector(".keep").checked}));
  setTimeout(()=>{location.href=`/api/jobs/${job.id}/export`;},500);};

steps(1);loadRecent();
</script></body></html>"""


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="127.0.0.1")
    args = p.parse_args()
    JOBS.mkdir(parents=True, exist_ok=True)
    load_env_token()
    app = create_app()
    print(f"Laugh Clip Studio on http://{args.host}:{args.port}  (Ctrl+C to stop)", flush=True)
    app.run(host=args.host, port=args.port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
