# 003: Move storage to Postgres

- **Date:** 2026-12-14
- **Status:** accepted

## Context
Stage 1 stored data in SQLite. Later stages need concurrent writers (Stage 4 workers), a
networked database for the API (Stage 3) and Docker (Stage 5). SQLite allows one writer at a
time and lives on local disk.

## Decision
1. **Postgres only.** SQLite support is removed, not kept behind an abstraction.
2. **Driver: psycopg 3** (`psycopg[binary]`), raw SQL. Stdlib has no Postgres driver, so a
   dependency is unavoidable. psycopg is sync today and has an async API if Stage 3 needs it.
3. **Connections run in autocommit;** every write uses an explicit `conn.transaction()` block.
   Transactions are visible in the code, not implied by the driver.
4. **Config:** `DATABASE_URL` env var (libpq URL). Tests use `TEST_DATABASE_URL`, which must name
   a database ending in `_test`, because the test suite drops and recreates its `public` schema.
5. **Local server:** `compose.yaml` runs Postgres 17 on host port 5433 (avoids clashing with a
   locally installed server on 5432). Any server that `DATABASE_URL` points to works.
6. **Tests:** one database per run. The session drops and recreates `public`, runs every
   migration, and each test truncates the tables. Migration tests run in throwaway schemas.
7. **Schema types change:**

| Column | SQLite | Postgres | Why |
|---|---|---|---|
| `id` | `INTEGER PRIMARY KEY` | `BIGINT GENERATED ALWAYS AS IDENTITY` | SQL-standard; unlike `SERIAL`, rejects manual ids that would desync the sequence |
| `*_at` | ISO `TEXT` | `TIMESTAMPTZ` | Real time type: comparison, ranges, time zones |
| `content_hash` | hex `TEXT` | hex `TEXT` | `BYTEA` halves the size but makes ad-hoc queries harder. Not worth it at this scale |

8. **Feed timestamps are parsed** into `datetime` when the feed is parsed. An unparseable
   `<updated>` rejects the whole feed, like any other invalid Atom (002).
9. **Existing SQLite data is discarded.** The feed returns the latest 10 releases, so a fresh
   fetch recovers them, but `first_seen_at` for those releases resets to the first Postgres run.

## Alternatives considered
- **Keep SQLite beside Postgres:** different placeholders, types and upsert rules in every query,
  for no use we have.
- **asyncpg:** async-only and faster, but forces async everywhere before Stage 3 needs it.
- **SQLAlchemy Core:** portable query building we don't need once SQLite is gone.
- **Transaction rollback per test:** fast, but `save_entries` commits its own transaction, so the
  test cannot wrap it.
- **testcontainers:** a container per test run with no setup, but needs a new dependency, a
  running Docker daemon and adds start-up time.

## Consequences
- Tests need a running Postgres and `TEST_DATABASE_URL`; `uv run pytest` alone no longer works
  on a bare machine.
- Concurrent fetches of the same feed are not designed for: counts of new releases could be
  wrong under two workers. Revisited in Stage 4.
- The CLI now has subcommands (`fetch`, `migrate`). `--db` is replaced by `--database-url`.
