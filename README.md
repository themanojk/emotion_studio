# Emotion Clip Studio

Finds emotional moments in long Hindi recordings and turns them into reviewed,
speaker-attributed, tagged TTS training clips. Everything runs on this Mac; no audio leaves it.

**Status:** laughter only, ported from the working prototype in `nocolour-voice-ai/scripts/`.
Other emotions (cry, sigh, gasp, scream; happy, sad, angry) come later as entries in
`categories.yaml`. See the PRD ("Laugh Clip Studio — PRD") for the full plan.

## Quick start

```bash
scripts/run.sh setup                     # .venv + dependencies (needs Python 3.10+, ffmpeg)
scripts/run.sh app                       # web app on http://127.0.0.1:8765
scripts/run.sh build ~/audio/learn.mp3 --at 17:09,41:39 --num-speakers 1 -v
scripts/run.sh diagnose ~/audio/learn.mp3
scripts/run.sh test
```

Optional: put `HF_TOKEN=hf_...` in `.env` for pyannote diarization (accept the terms of
`pyannote/speaker-diarization-community-1` first). Without it the built-in ECAPA + clustering
diarizer is used. Models (PANNs CNN14, Vosk Hindi, ECAPA) download once on first use.

## Layout

```
categories.yaml          what to look for: model classes, tag, threshold, min length per category
emotion_clips/
  audio.py               load, resample, list files, times, downloads
  categories.py          reads and checks categories.yaml
  detect.py              PANNs event scores per category, region finding, marked-moment growth
  speakers.py            diarization (pyannote / lite), voice fingerprints, ownership of moments
  asr.py                 Vosk Hindi (default) and faster-whisper
  text.py                Hindi checks, cleaning, <laugh> / <laughing>…</laughing> tags
  clips.py               build: cut owner-only, whole-word clips, filters, writer
  cli.py                 emotion-clips build | diagnose | app
  diagnose.py            what the detector hears in one file
  app/server.py, page.html   local web app (Flask, 127.0.0.1 only)
tests/                   unit tests + parity tests against prototype/
prototype/               untouched copy of the prototype scripts, kept until parity is confirmed on real audio
data/                    jobs, builds and exports (gitignored)
```

## Known gotchas (from the prototype)

- Vosk 0.3.45 has no macOS wheel; requirements pin `<0.3.45` on macOS.
- `panns_inference` fetches its files with `wget`; `detect.py` downloads them itself to `~/panns_data`.
- `pyannote` on a whole long file is slow on a Mac CPU; only ±45 s around each moment is diarized,
  and diarization is skipped with `--num-speakers 1`.
