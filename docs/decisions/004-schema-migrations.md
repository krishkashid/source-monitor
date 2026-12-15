# 004: Schema migrations

- **Date:** 2026-12-14
- **Status:** accepted

## Context
Stage 1 ran `CREATE TABLE IF NOT EXISTS` on every connect. That cannot change an existing table
(adding a column is silently skipped) and gives no record of which schema a database has. With
several processes in later stages, the schema needs one owner and a version.

## Decision
1. **Hand-rolled runner** (~100 lines, stdlib + psycopg). Migrations are numbered SQL files in
   `src/source_monitor/migrations/`, named `NNNN_description.sql`, applied in order.
2. **`schema_migrations` table** records `version`, `name`, `checksum` (sha256 of the file) and
   `applied_at`.
3. **Each migration runs in its own transaction** together with its `schema_migrations` row.
   Postgres DDL is transactional, so a failed migration leaves no partial schema.
4. **Explicit command:** `source-monitor migrate`. Nothing migrates on startup.
   `source-monitor fetch` checks the schema first and refuses to run (exit 2) unless the database
   is at exactly the latest version the code knows.
5. **Concurrent runners are serialised** with a Postgres advisory lock held for the whole run.
   A second runner waits, then finds nothing left to apply.
6. **Applied migrations are immutable.** If an applied file's checksum no longer matches, the
   runner refuses to continue. Fixes go in a new migration.
7. **Forward-only.** No down migrations; a mistake is fixed by a new migration.
8. **First migrations:** `0001_baseline` (schema from 003) and `0002_releases_last_seen_at`,
   which adds `releases.last_seen_at`, updated on every fetch that contains the release.

## Alternatives considered
- **Alembic:** the industry default, but pulls in SQLAlchemy, which we don't otherwise use, and
  hides the mechanism this project is meant to teach.
- **yoyo-migrations / dbmate:** smaller, but still a dependency (dbmate is a Go binary outside
  `uv`) for something we can write and test in a hundred lines.
- **Migrate on startup:** convenient with one process; with N workers starting together every one
  races to migrate, and a bad migration takes down every process at once.
- **Down migrations:** rarely tested, so rarely work when needed, and cannot restore dropped data.

## Consequences
- Deployment order is fixed: run `migrate`, then start the new code. New code against an old
  schema fails fast instead of failing mid-run.
- The code must stay compatible only with its own schema version: no expand/contract scheme yet.
  Zero-downtime deploys (old and new code on one schema) are a Stage 7 concern.
- We own the runner's bugs. If needs grow (branching, data migrations in Python), revisit Alembic.
- `last_seen_at` falls behind both when a release is deleted and when it drops out of the
  feed's latest 10, so it alone cannot tell deletion from age.
