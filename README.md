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
make dev                      # API on http://127.0.0.1:8000, frontend on http://127.0.0.1:5173
```

## Everyday commands

```bash
make help                                              # every target
uv --directory backend run emotion-clips sources add ../data/learn.mp3 --num-speakers 1
uv --directory backend run emotion-clips build --input ../data/learn.mp3 --at 17:09,41:39 --num-speakers 1
uv --directory backend run emotion-clips stats         # clips and minutes per emotion and speaker
make legacy-app                                        # prototype UI (upload, mark, build, export) until the React app has it
make check                                             # lint, type checks, tests (what CI runs)
```

Every command logs at INFO; add `-v` for DEBUG or `-q` for warnings and errors only. The full
DEBUG log is in `data/logs/emotion-clips.log`.

## Layout

```
backend/
  src/emotion_clips/
    api/          FastAPI app and routes (/api/v1/health, /stats, /sources)
    core/         settings, logging, category catalogue
    db/           models (tenants, users, projects, sources, speakers, categories, runs, moments,
                  clips, exports), session, repo, ingest, migrations/
    pipeline/     audio, detect (PANNs), speakers, asr (Vosk / Whisper), text, clips, diagnose
    services/     use cases shared by the API, CLI and workers
    worker/       Dramatiq broker and actors
    legacy_app/   the prototype's Flask UI, kept until the React app replaces it
    cli.py        emotion-clips db | sources | stats | build | diagnose | app
  tests/
frontend/         React + TypeScript + Vite (Dashboard, Library; Review, Clips, Speakers, Exports next)
config/categories.yaml
docker-compose.yml   Postgres 17 + Redis 7 (127.0.0.1 only)
docs/             architecture, decision records
prototype/        untouched copy of the laugh prototype (parity tests compare against it)
data/             gitignored: recordings, clip library, caches, logs, backups
```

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
