# 012: Bounding API requests when the database is hung

- **Date:** 2026-12-25
- **Status:** accepted

## Context
Failure testing (011) paused Postgres, and an API request got no answer within 30 s. The request
holding a pooled connection was blocked in the pool's check, waiting for a reply with no deadline.
The pool's `timeout` covers only waiting for a connection.

`statement_timeout` is enforced by the server, so it cannot help when the server is frozen. TCP
keepalives and `tcp_user_timeout` are not expected to either, since the frozen container's kernel
still acknowledges packets (not tested).

## Decision
1. **The API's connections give up after 3 s** without a reply: a `psycopg.Connection` subclass
   gives `wait` a default `timeout`, passed to the pool as `connection_class`. The connection is
   closed, the pool replaces it, and the request gets a 503.
2. **`connect_timeout=3`,** so that the pool's attempts to replace a connection also end.
3. **API only.** The worker has a watchdog (008), and its save transaction needs a different bound.
4. **Check:** `tests/test_api_hung_database.py` puts a TCP proxy in front of the test database and
   stops forwarding, so it runs in CI without pausing a container.

## Alternatives considered
- **Async endpoints with `asyncio.timeout`:** a documented way to bound the whole request, but it
  rewrites every endpoint and reverses 006.
- **A watchdog thread that shuts down sockets:** more code, and it races with connection reuse.
- **`statement_timeout`, keepalives:** see Context.

## Consequences
- `wait` and `psycopg.errors._WaitTimeout` are not a documented extension point. A psycopg upgrade
  could remove the bound; the test is what would catch it.
- The limit is per wait, not per request. A request normally gets its 503 after about 5 s (the pool
  timeout), but one that gets a connection late and then hangs can take about 8 s or more (an
  estimate, not measured).
- A healthy but slow query also fails after 3 s.
- A request's thread is still held until the limit, so a hung database still slows everything that
  shares the thread pool.
- The worker's behaviour with a hung database (011) is unchanged.

Checked by hand against a paused Postgres container: 1 and 15 concurrent requests got 503 after 5 s,
and 200 after unpausing.
