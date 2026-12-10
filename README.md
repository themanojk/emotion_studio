# Emotion Clip Studio

Finds emotional moments in long Hindi recordings and turns them into reviewed,
speaker-attributed, tagged TTS training clips, with a database that counts clips and minutes per
emotion, speaker and source. Everything runs on this Mac; no audio leaves it.

**Status:** laughter only. Other emotions come later as entries in `config/categories.yaml`.
Design: `docs/architecture.md`. Rules: `CONTRIBUTING.md`.

## Requirements

macOS on Apple Silicon (Linux works too), Docker Desktop, [uv](https://docs.astral.sh/uv/),
Node 22 with pnpm (`corepack enable`), ffmpeg (`brew install ffmpeg`).

## First run

```bash
cp .env.example .env          # optional: HF_TOKEN for pyannote diarization
make setup                    # backend with ML models, frontend, git hooks (first time: several minutes)
make db                       # Postgres + Redis in Docker, migrate, seed tenants and users
make dev                      # API, job worker and frontend (http://127.0.0.1:5173); Ctrl+C stops them
```

## In the app

Upload → scan → review → export, all at http://127.0.0.1:5173:

1. **Library → Upload recordings** (wav, mp3, m4a, flac…; several at once is fine). It is copied to `data/sources/` and a
   worker scans it for laughter at once (scores cached in `data/scores/`). The same audio
   uploaded twice is recognised and not added again.
2. **Answer the moments** on the recording's page, strongest first: each snippet plays by itself;
   `Y` yes, `N` no, `→` skip, `U` undo. Then **Build clips from Yes answers** (speakers,
   transcription and cutting run on the worker).
3. **Review**: the laughter is pre-marked; listen, then `A` approves the clip as heard (spans,
   text, speaker, checks, split in one step) and opens the next. Set rights once per recording.
   Laughing clips then need a different person in the "Second listener" queue.
4. **Exports**: pick Training-ready (fully reviewed), Approved or All, and the package
   (`manifest.jsonl`, `annotations/`, `audio/` 24 kHz WAV + archive FLAC, the contract,
   `index.html`) is written to `data/exports/` and downloaded as a ZIP, in the same layout as
   `data/reference-package`.

## Everyday commands

```bash
make help                                              # every target
uv --directory backend run emotion-clips sources add ../data/learn.mp3 --num-speakers 1
uv --directory backend run emotion-clips build --input ../data/learn.mp3 --at 17:09,41:39 --num-speakers 1
uv --directory backend run emotion-clips stats         # raw / candidate / approved / unreviewed hours, per label and speaker
uv --directory backend run emotion-clips export --out ../data/exports/2026-12-10   # dataset package (see below)
uv --directory backend run emotion-clips import ../data/reference-package --project reference
make legacy-app                                        # prototype UI (upload, mark, build, export) until the React app has it
make check                                             # lint, type checks, tests (what CI runs)
```

Every command logs at INFO; add `-v` for DEBUG or `-q` for warnings and errors only. The full
DEBUG log is in `data/logs/emotion-clips.log`.

## Layout

```
backend/
  src/emotion_clips/
    api/          FastAPI app and routes (/api/v1: health, stats, sources, moments, jobs, clips)
    core/         settings, logging, category catalogue
    db/           models (tenants, users, projects, sources, speakers, categories, runs, moments,
                  clips, exports), session, repo, ingest, migrations/
    pipeline/     audio, detect (PANNs), speakers, asr (Vosk / Whisper), text, clips, diagnose
    services/     use cases shared by the API, CLI and workers
    worker/       Dramatiq broker and actors
    legacy_app/   the prototype's Flask UI, kept until the React app replaces it
    dataset/      the dataset contract: records, audio extraction, review, stats, export/import
    cli.py        emotion-clips db | sources | stats | export | import | build | diagnose | app
  tests/
frontend/         React + TypeScript + Vite (Dashboard, Library, Moments, Review; Clips, Speakers, Exports next)
config/categories.yaml
config/dataset/   field-contract.json + collection-rules.txt (aayam-expressive-1.0), copied into every export
docker-compose.yml   Postgres 17 + Redis 7 (127.0.0.1 only)
docs/             architecture, decision records
prototype/        untouched copy of the laugh prototype (parity tests compare against it)
data/             gitignored: recordings, clip library, caches, logs, backups
```

## The dataset (what we deliver)

Every clip is one record of the **aayam-expressive-1.0** contract (`config/dataset/`), and an
export looks exactly like `data/reference-package`:

```
manifest.jsonl  annotations/<n>.json  audio/<n>-24k.wav  audio/<n>-archive.flac
field-contract.json  collection-rules.txt  index.html
```

- `build` cuts each clip straight from the original recording: a lossless FLAC at the source's
  native rate and channels, and a 24 kHz mono 16-bit WAV (explicit channel average, no
  denoise), both checksummed. Clip IDs are `source-<sha12>-speakerturn-<start ms>-<end ms>`,
  display numbers `<recording>-<clip>` (e.g. `1-221`).
- Machine output stays separate from review: draft ASR, word timings, laughter suggestions and
  the proposed speaker never fill a reviewed field. Null means not checked yet.
- Reviewed delivery spans (`neutral`, `speaker_smiling`, `speaker_laughing_words`,
  `standalone_laughter`) never overlap; time no span covers is unknown, not neutral.
- `training_eligible` is computed from the gates (review, rights, speaker, verbatim text,
  language, quality checks, split); every review change keeps the previous record as a revision.
- `stats` counts the union of intervals, so overlapping clips are never counted twice.
- `export` refuses invalid records or audio whose checksum changed. `import` then `export` of
  the reference package reproduces its manifest, annotations and audio byte for byte (test).

## Database

Postgres in Docker, schema managed by Alembic (`make migrate`, `make migration m="..."`).
`make seed` creates two tenants (`littra`, `demo`) with users and a default project each. Until
login exists, the CLI and API act for `EMOTION_CLIPS_DEFAULT_TENANT` (default `littra`).
`make backup` writes a `pg_dump` to `data/backups/`.

## Known gotchas (from the prototype)

- Vosk 0.3.45 has no macOS wheel; the ML extra pins `<0.3.45` on macOS.
- `panns_inference` fetches files with `wget`; the pipeline downloads them itself to `~/panns_data`.
- pyannote on a whole long file is slow on a Mac CPU; only ±45 s around each moment is diarized,
  and diarization is skipped with `--num-speakers 1`.

## Private GCS media and YouTube imports

Media now defaults to the private `voice-emotion` GCS bucket, using Application Default
Credentials and short-lived signed playback URLs. The Library accepts authorized YouTube URLs
with permission evidence and reuses canonical video IDs and identical decoded audio. Local
uploads and CLI ingestion also require permission. Use `EMOTION_CLIPS_MEDIA_STORAGE=local`
only for explicit offline development. Apply database migrations before starting the updated app.

See [media storage setup and rollout](docs/media-storage.md) for ADC/IAM/CORS, existing-asset
backfill, concurrency behavior, clip identity, Chromaprint evaluation and deployment blockers.
