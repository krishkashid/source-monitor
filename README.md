# source-monitor

Pulls data from official APIs and RSS feeds on a schedule, stores it in SQL, detects changes, exposes an API, and sends alerts.

Learning project: built in stages (see `CLAUDE.md`).

## Setup

```bash
uv sync
cp .env.example .env
docker compose up -d
uv run --env-file .env source-monitor migrate
uv run --env-file .env pytest
uv run ruff check . && uv run ruff format --check .
```

## Use

```bash
uv run --env-file .env source-monitor feeds add https://github.com/anthropics/claude-code/releases.atom
uv run --env-file .env source-monitor worker   # fetch feeds hourly until stopped
uv run --env-file .env source-monitor fetch    # fetch all live feeds once, now
uv run --env-file .env source-monitor serve
```

A feed that keeps failing permanently is marked dead; `source-monitor feeds revive URL` retries it.

API docs: http://127.0.0.1:8000/docs
