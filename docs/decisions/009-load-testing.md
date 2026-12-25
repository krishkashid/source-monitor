# 009: Load testing

- **Date:** 2026-12-24
- **Status:** proposed

## Context
Stage 6 has to show how far one machine gets before something breaks, and whether a change helps.
007 left shared rate-limit backoff, and 008 per-URL metric labels, to be revisited here.

## Decision
1. **Targets:**

| Part | Pass if |
|---|---|
| Workers | 10,000 feeds fetched hourly (2.8/s): oldest overdue age stays under 5 min |
| API | 50 req/s while workers run: p95 under 200 ms, no 5xx |

2. **Fake source:** a local server, never GitHub. Lognormal latency with a 300 ms median; 95% OK,
   3% 429 or 500, 1% 404, 1% hang past the socket timeout; 5% of good responses add a release and
   5% edit one. Replies depend on the seed, the feed and that feed's request count.
3. **Data:** a separate Compose project, seeded with 10,000 feeds and 1,000,000 old releases.
4. **Measurement:** worker logs (rate, duration), Prometheus (overdue age), `pg_stat_statements`
   (query time), k6 (API latency and errors), `docker stats`.
5. **Runs:** a warm-up, then a 10 min drain (throughput) and a 30 min steady run (targets), both with
   one worker first. See `loadtest/README.md`.
6. **Scaling lever:** more worker processes (`--scale worker=N`). `SKIP LOCKED` already makes this
   safe. Threads would break the `SIGALRM` watchdog, and async is a rewrite.

The steady run is 30 min, not the 15 first drafted. At about 2 fetches/s against 2.8/s due, a worker
is only some 4 min behind after 15 min, so one that cannot keep up would pass.

## Predictions
Written before the first measured run, but after short checks that showed about 2 fetches/s per
worker and, unloaded, 117 ms for `/repos`.

1. One worker falls behind first: at 0.5 s per fetch it does 2/s.
2. `/repos` breaks the API target at 1,000,000 releases, then the connection pool times out with
   503s.
3. The claim query stays minor at 10,000 feeds despite having no index. Least certain.

## Results

| Run | Workers | Fetches/s | p95 fetch | Oldest overdue | API p95 | 5xx | Top query (total time) |
|---|---|---|---|---|---|---|---|
| A drain, 10 min | 1 | 1.91 | 1160 ms | n/a | n/a | n/a | claim, 3.0 ms mean |
| B steady, 30 min | 1 | 1.99 | 1258 ms | 540 s, rising | 95 ms | 0 of 90,001 | `/repos`, 72 ms mean |

First measured runs, 2026-12-24, no fixes applied.

- **Worker target: failed.** Overdue age was 287 s after 15 min and 540 s after 30 min.
- **API target: passed.** No request failed or was dropped, and the pool never timed out.
- **Prediction 1: right.** One worker does about 2 fetches/s.
- **Prediction 2: wrong.** `/repos` p95 was 105 ms. It and `/releases?repo=` (55 ms) still took about 99%
  of the time of the eight costliest queries, with Postgres at 119% CPU in one sample.
- **Prediction 3: right.** The claim query averaged 0.7 ms in run B.
- `/repos` returns every repo, about 800 kB per response (7.3 GB over run B).

### Run B with 2 workers, 2026-12-25

On a reset and warmed-up stack, without run A first. Prediction, written before the run: oldest
overdue stays under 30 s, and API results do not change noticeably. **Both right; both targets pass.**

| Run | Workers | Fetches/s | p95 fetch | Oldest overdue (max) | API p95 | 5xx | Top query (total time) |
|---|---|---|---|---|---|---|---|
| B steady, 30 min | 2 | 2.88 | 1228 ms | 15 s | 96 ms | 0 of 90,001 | `/repos`, 73 ms mean |

2.88/s is what fell due, retries included, not the capacity of 2 workers. From the 1-worker runs that
is about 4/s, so roughly 1.4 times the target load; not measured.

## Alternatives considered
- **Load testing against GitHub:** rate limits, unrepeatable, and unfair to the service.
- **Our own load generator:** k6 keeps a fixed arrival rate and reports percentiles already.

## Consequences
- The traffic mix (10% `/repos`, 40% release lists, 30% release detail, 20% versions) is a guess and
  strongly affects the API result.
- 10,000 feeds from one address is probably unrealistic: GitHub would likely throttle first. Shared
  backoff stays untested unless the fake server sends 429 to every feed at once.
- A 30 min run misses slow problems such as table bloat.
- 5 min and 200 ms are chosen, not derived from a user's need.
- Per-URL metric labels have no pass or fail line.
