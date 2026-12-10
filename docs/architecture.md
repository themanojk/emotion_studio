# Architecture

The agreed design (stack, layout, job flow, API, screens, coding rules, decisions) is the
"Emotion Clip Studio — architecture and project structure" doc:
https://claude.ai/artifact/B84NtrD5MrF3ZxXA8nr59P

Summary:

| Part | Choice | Runs |
|---|---|---|
| Frontend | React 19 + TypeScript, Vite, React Router, TanStack Query, Tailwind v4, shadcn/ui (Radix), wavesurfer.js | natively, `make web` (127.0.0.1:5173) |
| API | FastAPI + Pydantic v2 | natively, `make api` (127.0.0.1:8000) |
| Workers | Dramatiq on Redis | natively, `make worker` |
| Database | Postgres 17, SQLAlchemy 2 + Alembic | Docker, `make up` (127.0.0.1:5433) |
| Queue | Redis 7 | Docker, `make up` (127.0.0.1:6380) |
| Pipeline | PANNs (events), pyannote / ECAPA (speakers), Vosk Hindi (text) | inside workers and the CLI |

Tenancy: `tenants` → `users` and `projects` → `sources` → `moments` / `clips` → `delivery_spans`,
`clip_revisions`. A clip row is one aayam-expressive-1.0 record (see README, "The dataset");
`backend/src/emotion_clips/dataset/` converts rows to records and back, and owns export/import. There is no login
yet; the CLI and API act for `EMOTION_CLIPS_DEFAULT_TENANT` (seed: `littra`).

Decision records: `docs/decisions/`.
