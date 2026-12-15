# 006: Read-only HTTP API

- **Date:** 2026-12-15
- **Status:** accepted

## Context
Stored releases are only reachable through SQL. Stage 3 exposes them over HTTP. Two processes now
use the database: the `fetch` CLI writes, the API reads.

## Decision
1. **FastAPI, read-only, bound to localhost.** No authentication while both hold. Started with
   `source-monitor serve` (default `127.0.0.1:8000`), so localhost is the default, not a habit.
2. **Endpoints:**

| Endpoint | Returns |
|---|---|
| `GET /repos` | Each repo with `last_fetched_at` |
| `GET /releases?repo=&tag=&limit=&cursor=` | Release summaries, no content |
| `GET /releases/{id}` | Summary and current content (005) |
| `GET /releases/{id}/versions?limit=&cursor=` | Version metadata, newest first, no content |
| `GET /releases/{id}/versions/{version_id}` | One version with content |
| `GET /healthz` | Process is up; does not touch the database |
| `GET /readyz` | 200 if the database is reachable and its schema is current, else 503 |

3. **Identity:** URLs use `releases.id`. Responses include `entry_id` as the durable key. An unknown
   release is a 404 on every path below it, and a version is looked up by both ids.
4. **List order:** newest first by `(first_updated_at, id)`. `first_updated_at` is the feed
   `<updated>` of the first version we stored. Migration `0004` adds it to `releases`, backfills it
   and indexes `(first_updated_at, id)`. It never changes, so the copy cannot drift. It is not
   called `published_at` because the feed has no publish date.
5. **Cursor pagination:** the cursor is an opaque encoding of the last row's sort key; a malformed
   one is a 422. `limit` defaults to 20, maximum 100. One extra row is read to detect another page.
6. **Content** is returned as `content_html`: raw third-party HTML that clients must sanitise
   before rendering.
7. **Staleness:** `last_fetched_at` is `max(last_seen_at)` per repo. The API reports the time and
   does not judge it, since there is no schedule to compare with. Stale data does not fail `/readyz`.
8. **Sync endpoints** (`def`), which FastAPI runs in a thread pool, so the psycopg code is reused.
9. **Connection pool** (`psycopg_pool`) opened at startup, with a timeout on waiting for a
   connection. `serve` refuses to start unless the schema is current, like `fetch` (004). If the
   database becomes unavailable later, requests get a 503.
10. **Raw SQL in a query module; Pydantic models define the response.** A column change does not
    silently change the public contract.
11. **New dependencies:** `fastapi`, `uvicorn` (server), `psycopg[pool]`, and the HTTP client that
    FastAPI's test client needs (dev only).

## Alternatives considered
- **Offset pagination:** new releases shift rows, so pages repeat items.
- **Sort by `first_seen_at`:** every release in a run shares it, and the feed is newest-first, so
  the `id` tie-break would reverse each batch.
- **Sort by the latest `<updated>`:** edits move releases between pages during pagination.
- **`/repos/{owner}/{repo}/releases/{tag}`:** tags can contain `/`, `repo` goes stale after a rename,
  and `(repo, tag)` is not unique.
- **`entry_id` in URLs:** durable, but contains `:` and `/`.
- **`last_seen_at` per release as the staleness signal:** releases outside the feed's latest 10 look
  stale while fetching is healthy.
- **`fetch_runs` table now:** records failures, but the Stage 4 job queue will probably reshape it.
- **`POST /fetch`:** slow work inside a request. Needs the Stage 4 queue.
- **Async endpoints:** a second database access style, with no measured need.

## Consequences
- Rebuilding the database changes ids and breaks saved links.
- The list does not surface edits to old releases. "What changed since X" needs a separate endpoint
  over `release_versions`, left out until something uses it.
- A release edited before we first saw it sorts by its edit time.
- `/repos` cannot tell a failed fetch from one that never ran, omits repos that never succeeded, and
  shows a renamed repo's old name as stale forever.
- After a database restart the first requests can wait 5 s and get a 503: the pool discards dead
  connections one at a time, with backoff. It then recovers without a restart. Revisit in Stage 8.
- Exposing the API beyond localhost requires revisiting authentication and rate limits.
