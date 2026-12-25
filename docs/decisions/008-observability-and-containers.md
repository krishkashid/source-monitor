# 008: Logs, metrics, alert rules and containers

- **Date:** 2026-12-24
- **Status:** accepted

## Context
Stage 5 has to answer three questions when something goes wrong: is the data fresh, which feed is
failing and why, and is the worker making progress? Today none can be answered without SQL. Log
lines have no timestamp, `feeds.last_success_at` is not exposed, and an idle, stuck or stopped worker
look alike. In the local database the only feed had gone 8 days without a successful fetch, unnoticed.
007 also left open what restarts a stopped worker.

## Decision
1. **Logs:** one JSON object per line on stdout, using stdlib `logging` with our own formatter.
   Every line has `ts`, `level`, `event` and `role`; `feed_id`, `claim_no`, `error_class` and
   `duration_ms` appear where they apply.
2. **Metrics:** the API serves `GET /metrics` in the Prometheus text format, written by hand and
   computed from the `feeds` table on each scrape. Per feed, labelled by URL: last success as a Unix
   timestamp (`0` if never) and a dead flag. Across feeds: the age of the oldest overdue feed.
   If the database is unreachable, `/metrics` returns 503.
3. **Prometheus** runs as a Compose service with a pinned image and a data volume. It scrapes the
   API and evaluates three rules:

| Alert | Fires when | Catches |
|---|---|---|
| `FeedStale` | No success for 3 h, held for 15 min | Dead feed, stopped or stuck worker, long feed outage |
| `FeedDead` | The dead flag is 1, no hold (added 2026-12-25) | Dead feed, at once; `FeedStale` still fires later, as a backstop |
| `MetricsDown` | Scraping the API fails for 5 min | API or Postgres down, when `FeedStale` has no data |

   The fetch interval and the backoff cap are both 1 h, so 3 h is several missed chances. The hold
   lets a new feed, or a machine that has just woken, catch up.
4. **Alerts show in the Prometheus UI only.** Nothing is sent. Alertmanager and a receiver come later.
5. **Watchdog:** the worker sets `signal.alarm(90)` for each claim and fetch, and clears it before
   sleeping. If it fires, the process dies and Docker restarts it. 90 s is under the 2 min lease.
   The worker container needs `init: true`: the kernel ignores signals with a default action sent to
   PID 1. The kill itself logs nothing, so every fetch logs `fetch_started` first: the last such
   line before a restart names the feed.
6. **Containers:** one application image, run by these services:

| Service | Role |
|---|---|
| `postgres` | Database, with a healthcheck |
| `migrate` | Runs `migrate` once and exits |
| `worker`, `api` | Start after `postgres` is healthy and `migrate` has succeeded |
| `prometheus` | Metrics history and rules |

   `worker` and `api` use `restart: unless-stopped`. The worker has a 60 s stop grace period, so a
   running fetch can finish.
7. **Network:** `serve` binds `0.0.0.0` inside its container. Every published port (API 8000,
   Postgres 5433, Prometheus 9090) is bound to `127.0.0.1` on the host. This keeps 006's "no
   authentication while only this machine can reach it". Compose publishes Postgres on all
   interfaces today, which this fixes.
8. **Feed URLs with a user name or password are rejected** at `feeds add`. They cannot be fetched,
   and they would appear in the database, logs and metric labels.

## Alternatives considered
- **In-process counters:** each worker would need its own scrape endpoint, and counts reset on every
  restart.
- **`prometheus_client` and a logging library:** a few gauges and one formatter do not justify new
  dependencies.
- **Container healthcheck on a heartbeat file:** plain Compose restarts a container when it exits,
  not when it is unhealthy.
- **Alertmanager now:** reaches someone, but adds a service and a secret. Deferred.

## Consequences
- A stale feed is noticed only when someone opens the alerts page. The 8-day gap above could recur.
- Nothing alerts while the machine is asleep or Docker is stopped.
- Prometheus holds the history of feed state, but not fetch counts, error rates or latency. Those are
  only in the logs.
- Metrics disappear when the database does; `MetricsDown` is the only signal then.
- The watchdog cannot tell a hanging server from our own slow save. Both end in a strike at the next
  claim, so a healthy feed can be marked dead.
- A token in a URL's query string would still reach logs and metric labels.
- Per-URL labels suit a few feeds. Revisit in Stage 6.

## Verification
| Break | Expected |
|---|---|
| `promtool test rules` with made-up series | All rules fire on schedule |
| Stop Postgres for over 5 min | Worker restarts until it recovers; `MetricsDown` fires |
| Feed server that holds back headers past 90 s | Watchdog fires, worker restarts, feed gets a strike |
| Stop the worker | Last success ages; `FeedStale` fires after about 3 h |
| `docker compose stop` during a fetch | Fetch finishes, no strike |
