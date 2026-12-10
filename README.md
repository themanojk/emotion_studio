# Emotion Clip Studio

Finds emotional moments in long Hindi recordings and turns them into reviewed,
speaker-attributed, tagged TTS training clips. Everything runs on this Mac; no audio leaves it.

**Status:** laughter only, ported from the working prototype in `nocolour-voice-ai/scripts/`.
Other emotions (cry, sigh, gasp, scream; happy, sad, angry) come later as entries in
`categories.yaml`. See the PRD ("Laugh Clip Studio — PRD") for the full plan.

## Quick start

```bash
scripts/run.sh setup                     # .venv + dependencies (needs Python 3.10+, ffmpeg)
scripts/run.sh db-up                     # Postgres in Docker on 127.0.0.1:5433, schema migrated
scripts/run.sh sources add data/learn.mp3 --num-speakers 1
scripts/run.sh stats                     # clips and minutes per emotion and speaker
scripts/run.sh app                       # web app on http://127.0.0.1:8765
scripts/run.sh build ~/audio/learn.mp3 --at 17:09,41:39 --num-speakers 1 -v
scripts/run.sh diagnose ~/audio/learn.mp3
scripts/run.sh test
```

Optional: put `HF_TOKEN=hf_...` in `.env` for pyannote diarization (accept the terms of
`pyannote/speaker-diarization-community-1` first). Without it the built-in ECAPA + clustering
diarizer is used. Models (PANNs CNN14, Vosk Hindi, ECAPA) download once on first use.

## Database

Postgres 17 in Docker (`docker-compose.yml`, data in the `pgdata` volume, port 5433 on
127.0.0.1 only). The schema is managed with Alembic migrations in `emotion_clips/db/migrations/`;
`scripts/run.sh db-up` (or `emotion-clips db upgrade`) creates or upgrades it and syncs the
categories from `categories.yaml`. Audio files stay on disk; the database records them.

| table | one row per |
|---|---|
| projects | group of recordings whose speakers and settings belong together |
| sources | recording, identified by content hash (never added twice) |
| speakers | voice within a project (`spk_001`, optional name, merges) |
| categories | emotion from `categories.yaml` |
| runs | find / build / export, with parameters and model + config versions |
| moments | detected or marked moment: scores, decision (pending / accepted / rejected / needs_review), reason, reviewer |
| clips | training clip: emotion, speaker, times, transcript, tags, ASR confidence, kept or dropped |
| clip_moments | which moments a clip was cut for |
| exports | each exported dataset and its summary |

Changing the schema: edit `emotion_clips/db/models.py`, then run
`.venv/bin/python -c "from alembic import command; from emotion_clips.db.session import alembic_config; command.revision(alembic_config(), message='what changed', autogenerate=True)"`
and review the new file in `migrations/versions/`.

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
  cli.py                 emotion-clips db | sources | stats | build | diagnose | app
  manage.py              db / sources / stats commands
  db/                    models.py (schema), session.py (engine, migrations), repo.py (queries), migrations/
  diagnose.py            what the detector hears in one file
  app/server.py, page.html   local web app (Flask, 127.0.0.1 only)
tests/                   unit tests, DB tests (SQLite, or Postgres via EMOTION_CLIPS_TEST_PG), parity tests
docker-compose.yml       Postgres
prototype/               untouched copy of the prototype scripts, kept until parity is confirmed on real audio
data/                    jobs, builds and exports (gitignored)
```

## Known gotchas (from the prototype)

- Vosk 0.3.45 has no macOS wheel; requirements pin `<0.3.45` on macOS.
- `panns_inference` fetches its files with `wget`; `detect.py` downloads them itself to `~/panns_data`.
- `pyannote` on a whole long file is slow on a Mac CPU; only ±45 s around each moment is diarized,
  and diarization is skipped with `--num-speakers 1`.
