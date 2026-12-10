# Notes for Claude

Emotion Clip Studio: a local, multi-tenant app that finds emotional moments (laughter first) in
long Hindi recordings and turns them into reviewed, speaker-attributed, tagged TTS clips.

- Read `CONTRIBUTING.md` before changing code; its rules are binding.
- Layout: `backend/` (FastAPI, SQLAlchemy/Alembic, Dramatiq, the ML pipeline), `frontend/`
  (React + TS + Vite), `config/categories.yaml`, `docker-compose.yml` (Postgres + Redis only).
- The API and workers run natively on macOS (Docker can't use the Apple GPU). Don't move them into Docker.
- Before finishing a change: `make check` (lint, mypy strict, tsc, tests). DB tests also run on
  Postgres when `EMOTION_CLIPS_TEST_PG` is set.
- After changing an API route or schema: `make gen-api` and commit `frontend/src/api/schema.d.ts`.
- After changing `db/models.py`: `make migration m="..."`, then review the generated file.
- `prototype/` is the untouched laugh prototype. Parity tests compare the pipeline against it.
  Don't edit it.
- Never commit audio, models, `.env` or anything in `data/`.
- The delivered dataset must match `data/reference-package` (contract in `config/dataset/`).
  Machine output never fills a reviewed field; null means unreviewed. Keep
  `tests/test_package.py::test_reference_package_round_trip` passing (it runs when the package
  is present locally).
