# source-monitor

Learning project: a service that pulls from official APIs/RSS feeds on a schedule, stores data in SQL, detects changes, exposes an API, and alerts. Goal is to learn scalable, reliable, maintainable software and Claude Code workflows.

## Commands
- Install/sync: `uv sync`
- Add dependency: `uv add <pkg>` (dev: `uv add --dev <pkg>`) — never pip install
- Local Postgres: `docker compose up -d` (port 5433; see `.env.example`)
- Tests: `uv run --env-file .env pytest` (needs `TEST_DATABASE_URL`, db name must end in `_test`)
- Lint: `uv run ruff check .` (fix: `--fix`)
- Format: `uv run ruff format .`
- Migrate: `uv run --env-file .env source-monitor migrate`
- Run: `uv run --env-file .env source-monitor fetch`
- Serve API: `uv run --env-file .env source-monitor serve` (docs at http://127.0.0.1:8000/docs)
- New migration: add `src/source_monitor/migrations/NNNN_name.sql`; never edit an applied one

## Layout
- `src/source_monitor/` — package code
- `tests/` — pytest tests, mirror package structure
- `docs/decisions/` — one decision record per significant design choice (copy `000-template.md`)

## Rules
- Run tests and lint after every change; a task is not done until both pass.
- Official APIs and RSS only — no scraping.
- Type hints on all public functions.
- Tests target behavior, not implementation.
- No new dependency without stating why; prefer stdlib.
- Secrets via environment variables only; never commit `.env`.

## Learning mode
- The user designs; Claude critiques. When asked to build a feature, first ask for or challenge the user's design before writing code.
- Explain non-obvious choices briefly so the user can defend them without Claude.
- Suggest a decision record when a choice has real trade-offs.

## Current stage
Stage 3 — read-only FastAPI done (cursor pagination, `serve` command; ADRs 005/006). Next: Stage 4 (job queue, retries, idempotency).

Roadmap: 1 MVP → 2 Postgres + migrations → 3 FastAPI → 4 job queue, retries, idempotency → 5 logs/metrics/Docker → 6 load test + scale → 7 CI/CD → 8 failure testing.
