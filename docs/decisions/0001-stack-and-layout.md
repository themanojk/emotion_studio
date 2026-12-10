# 0001 Stack and repository layout

Date: 2026-12-10 · Status: accepted

## Context

The laugh prototype was a set of scripts with a single-page Flask app. The product needs to count
clips and minutes per emotion consistently, support several emotions through config, serve several
tenants later, and stay fully local on a Mac.

## Decision

- One monorepo: `backend/` (Python 3.12, uv) and `frontend/` (React + TypeScript + Vite, pnpm).
- FastAPI for the API, Dramatiq workers on Redis for long ML jobs, Postgres as the system of record,
  SQLAlchemy 2 + Alembic for the schema.
- Postgres and Redis run in Docker. The API and workers run natively, because Docker on macOS cannot
  use the Apple GPU and runs CPU-heavy models more slowly.
- Multi-tenant from the start: `tenants` and `users` tables, every project belongs to a tenant. No
  login yet; the default tenant's owner is the acting user.
- Coding rules in `CONTRIBUTING.md`, enforced by pre-commit and CI.

## Consequences

- The prototype pipeline is kept and wrapped, not rewritten; parity tests guard its behaviour.
- The legacy Flask app stays until the React app covers upload, review, build, edit and export.
- Adding auth later means adding sessions and password hashes to `users`, not a schema redesign.
