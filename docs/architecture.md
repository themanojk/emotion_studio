# Architecture

The agreed design (stack, layout, job flow, API, screens, coding rules, decisions) is the
"Emotion Clip Studio — architecture and project structure" doc:
https://claude.ai/artifact/B84NtrD5MrF3ZxXA8nr59P

Summary:

| Part | Choice | Runs |
|---|---|---|
| Frontend | React 19 + TypeScript, Vite, React Router, TanStack Query, Tailwind v4, shadcn/ui (Radix), wavesurfer.js | natively, `make web` (127.0.0.1:5173) |
| API | FastAPI + Pydantic v2 | natively, `make api` (127.0.0.1:8000) |
| Workers | Dramatiq on Redis: queue `speakers` (splits) and `default` (scans, builds), one worker each | natively, `make worker`, or in the background: `make worker-service-install` |
| Database | Postgres 17, SQLAlchemy 2 + Alembic | Docker, `make up` (127.0.0.1:5433) |
| Queue | Redis 7 | Docker, `make up` (127.0.0.1:6380) |
| Pipeline | PANNs (events), pyannote / ECAPA (speakers), Vosk Hindi (text) | inside workers and the CLI |

Tenancy: `tenants` → `users` and `projects` → `sources` → `moments` / `clips` → `delivery_spans`,
`clip_revisions`. A clip row is one aayam-expressive-1.0 record (see README, "The dataset");
`backend/src/emotion_clips/dataset/` converts rows to records and back, and owns export/import. There is no login
yet; the CLI and API act for `EMOTION_CLIPS_DEFAULT_TENANT` (seed: `littra`).

Jobs (`backend/src/emotion_clips/services/jobs.py`): each worker re-sends a queued job whose
message is gone from Redis (up to 3 times), carries on a speaker split whose worker stopped mid-job
(it resumes from its checkpoints) and marks other silent jobs interrupted: once when it starts,
then every minute. People can cancel a job (it stops at its next step; saved work stays) or start
a failed one again. A worker reloads itself, between jobs, when the code changed.

Decision records: `docs/decisions/`.
