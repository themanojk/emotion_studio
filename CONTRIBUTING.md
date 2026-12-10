# Contributing

These rules apply to every change. Pre-commit hooks and CI enforce most of them (`make check` runs
what CI runs). The full reasoning is in the architecture doc linked from `docs/architecture.md`.

## Architecture rules

1. **Layers only call downward:** `api` → `services` → `db` and `pipeline`. Routers hold no SQL and
   no ML. `pipeline/` imports nothing from `api`, `db` or `worker`. Workers call services, never routers.
2. **Emotions are config, not code.** Category names, model classes, tags and thresholds come only
   from `config/categories.yaml`. The string `"laugh"` appears only there and in tests (the ported
   pipeline still has it; it is being generalised).
3. **One source of truth per fact.** Postgres holds state. Files hold only audio and score caches,
   and every file is referenced from a row, by a path relative to the data folder. The frontend's
   API types are generated (`make gen-api`), never hand-written.
4. **Settings only from `core/settings.py`** (environment / `.env`, prefix `EMOTION_CLIPS_`). No
   `os.environ` elsewhere, and no hard-coded paths, ports or model names.
5. **Schema changes only through Alembic migrations.** Edit `db/models.py`, run
   `make migration m="what changed"`, review the generated file in `db/migrations/versions/`, then
   `make migrate`. A migration is never edited after it has been applied anywhere.
6. **Every row belongs to a tenant** (through its project). Queries that list or count data always
   filter by tenant.
7. **Architecture changes get a short decision record** in `docs/decisions/`.

## Python (backend, workers, pipeline)

| Area | Rule |
|---|---|
| Tooling | Python 3.12, uv (environment + `uv.lock`) |
| Format | ruff format, line length 110, double quotes |
| Lint | ruff: E, F, W, I, B, UP, SIM, N, RUF, PTH, ANN |
| Types | Hints on every signature. mypy `--strict` for `core`, `api`, `services`, `db` models/session, `worker` |
| Naming | `snake_case` modules, functions, variables; `PascalCase` classes; `UPPER_CASE` constants. `sr` (sample rate) is the only allowed short name |
| Units in names | `start_s`, `duration_s`, `anchor_ms`, `size_bytes`. In-memory times are seconds (float); moment times in the DB are integer ms |
| API models | Pydantic schemas in and out; ORM objects never leave a route |
| Database | SQLAlchemy 2.0 style (`select()`, `Mapped[]`). One session per request or job, committed at the boundary |
| Errors | Domain exceptions (`TenantNotFoundError`) mapped to clear messages. No bare `except`. `except Exception` only at job and request boundaries, always logged with the stack |
| Logging | `logger = logging.getLogger(__name__)` in every module; `%s` arguments in new code. `print` only for CLI output meant for the user. Levels below |
| Docs | One-line docstring on public functions. Comments say why |
| Tests | pytest. Every bug fix adds a test that failed before. DB tests also run on Postgres in CI. New code: 80% line coverage |

### Logging levels

| Level | Use for | Example |
|---|---|---|
| DEBUG | Detail useful when chasing a problem | `spk_002 similarity 0.71`, every skipped candidate |
| INFO | Steps a user wants to follow | `step: diarization part 2/3`, `Added source #4 learn.mp3` |
| WARNING | Something degraded but the run continues | `pyannote not available - using the lite diarizer` |
| ERROR | An item or command failed | `learn.mp3 failed (...)` with the stack trace |

The console shows INFO (`-v` DEBUG, `-q` warnings and errors). `data/logs/emotion-clips.log` always
has DEBUG, rotated at 10 MB. Context (`tenant`, `file`, `source`, `run`) is attached with
`log_context(...)` / `bind_context(...)` and appears on every line.

### Not yet at the full rule set

Ported prototype code is brought up to the full rules module by module. Until then it has relaxed
ruff rules and no strict mypy (see `pyproject.toml`): `pipeline/*`, `legacy_app/*`, `cli.py`,
`manage.py`, `db/ingest.py`, `db/repo.py`. Remove a module from those lists when you clean it up.

## TypeScript and React (frontend)

| Area | Rule |
|---|---|
| Compiler | `strict`, `noUncheckedIndexedAccess`, `noImplicitOverride`. `any` is a lint error; use `unknown` and narrow |
| Format and lint | Prettier (width 100, double quotes, semicolons). ESLint: typescript-eslint strict, react-hooks, jsx-a11y |
| Components | Function components and hooks. One component per file. Props typed with `type Props` |
| File names | Components `PascalCase.tsx`, hooks `useThing.ts`, others `kebab-case.ts` |
| Structure | `features/<area>/` imports only from `components/`, `api/`, `lib/`, never another feature |
| Data | Server data only through the query hooks in `src/api/`. No `fetch` in components (lint error) |
| Styling | Tailwind classes and the theme tokens in `src/index.css` (light and dark); no raw colours, no inline `style` except computed values (e.g. waveform positions) |
| UI kit | shadcn/ui in `src/components/ui/`, added with `pnpm dlx shadcn@latest add <name>` and kept close to generated (the one-component-per-file and naming rules don't apply there). Pages build on those and on the shared app components in `src/components/` |
| Accessibility | Every action reachable by keyboard; every control labelled; colour never the only signal |
| Tests | Vitest + Testing Library; Playwright for the main flows once they exist |

## Git

- One branch per change: `feat/review-queue`, `fix/vosk-sample-rate`.
- Conventional Commits: `feat:`, `fix:`, `refactor:`, `test:`, `docs:`, `chore:`.
- Small pull requests, squash-merged into `main`. `main` always passes CI.
- Hooks block audio and model files, anything over 1 MB, and private keys.
- No secrets in git. Every variable is in `.env.example` with a one-line explanation.
- English in identifiers, comments and commits. Hindi only in data, fixtures and UI copy.
