# source-monitor

Pulls data from official APIs and RSS feeds on a schedule, stores it in SQL, detects changes, exposes an API, and sends alerts.

Learning project: built in stages (see `CLAUDE.md`).

## Setup

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```
