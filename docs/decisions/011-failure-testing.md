# 011: Failure testing

- **Date:** 2026-12-25
- **Status:** accepted

## Context
Tests already show that a killed worker, SIGTERM during a fetch, a superseded claim and a failed save
are handled. The verification table in 008 has no recorded results, and nothing shows what happens
when the database is down or hung, or when a fault of ours keeps hitting a healthy feed.

## Decision
1. **Experiments:**

| # | Failure | Expected | Harness |
|---|---|---|---|
| 1 | Postgres stopped for 6 min | Recovers without help; API answers 503 | Compose |
| 2 | Postgres paused (hung) for 6 min | Recovers without help; API answers 503 in bounded time | Compose |
| 3 | Save blocked past the watchdog | Worker dies, nothing is stored, the retry succeeds; six in a row kill the feed | pytest |
| 4 | Worker killed during a fetch, repeatedly | Docker restarts it; six in a row kill the feed | Compose |

2. **Invariants,** checked after recovery (`failure/invariants.sql`): every release has a version, no
   version repeats the one before it, no lease is abandoned, no healthy feed is dead. Every healthy
   feed also gets a new `last_success_at`.
3. **Strikes for our own faults:** unchanged (007, 008). Experiments 3 and 4 show the cost.
4. **Detection:** no new alerting. For each experiment, record which signal appears and after how
   long. Having only logs is a finding, not a failure.
5. **Harness:** logic in pytest, so that CI runs it. Restarts and alerts in scripts against a
   separate Compose project, run by hand. See `failure/README.md`.
6. **Fix policy:** record every result. Fix within Stage 8 only if data is wrong or the system does
   not recover by itself. Everything else is a follow-up.

## Predictions
None: the user chose to run without them. Before the full runs, 20 s checks of the scripts had shown
that with Postgres stopped the API answered 503 after 5 s and the worker restarted in a loop, that
with Postgres paused an API request got no answer within 30 s, and that both recovered.

## Results
Run 2026-12-25, one run each. Times come from a sample every 10 to 15 s.

| # | Expected met? | Recovery | Signal |
|---|---|---|---|
| 1 Postgres stopped 6 min | Yes | By itself; feed fetched within 53 s of Postgres starting | API 503 after 5 s; `MetricsDown` fired about 5.5 min into the outage; worker restarted 15 times |
| 2 Postgres paused 6 min | **Partly** | By itself; feed fetched within 10 s of unpausing | `MetricsDown` fired about 5.5 min into the outage; later API requests got 503 after 5 s |
| 3 Save blocked past the watchdog | Yes | Retry succeeds; after six in a row, only `feeds revive` | `source_monitor_feed_dead`; no log line from the kill |
| 4 Worker killed during a fetch | Yes | Docker restarted it each time; after six kills, only `feeds revive` | `source_monitor_feed_dead`; no alert seen |

The invariants held in every run, apart from the dead feed that experiments 3 and 4 cause on purpose.

Findings, as of these runs. The API hang was fixed afterwards (012) and dead feeds now raise the
`FeedDead` alert (008). The worker's behaviour on a hung database is unchanged.

- **The API can hang on a hung database.** The first request after the pause got no answer within
  30 s, so "503 in bounded time" was not met. The likely cause is that nothing limits a query on a
  pooled connection (no statement or socket timeout); not verified. One connection was open here.
  Under load, more requests may hang; not tested.
- **A dead feed raises no alert at once.** No rule reads `source_monitor_feed_dead`. `FeedStale`
  should fire 3 h after the last success; not observed in these runs.
- **A hung database costs the worker 90 s, then 130 s per retry.** The watchdog kills the first
  query; later starts give up at the driver's default connect timeout.
- **A stopped database leaves the worker in a restart loop,** with Docker's delay growing to about
  1 min, which also delays recovery by up to that much.
- The first version of the experiment 4 script set a lease on a free feed, which added a strike, so
  the feed died after five kills. Fixed, and the experiment rerun.

Under the fix policy, data was never wrong and both outages recovered without help. The dead feed in
3 and 4 does not, but that is the accepted behaviour from 007 and 008. Kept after seeing the
results: `feeds revive` fixes it, and six crashes of our own in a row should be rare. The API hang and
the missing alert for a dead feed were handled as follow-ups.

## Alternatives considered
- **A separate crash counter with a higher limit:** fairer to healthy feeds, but needs a migration.
  Rejected for now.
- **Never striking on a crash:** a feed that crashes its worker would be retried forever.
- **A chaos tool (Toxiproxy, Pumba):** `docker compose stop`, `pause` and `kill` cover these cases
  without a new dependency.
- **`docker kill` for experiment 4:** Docker treats it as a manual stop and may not restart the
  container, so the script kills the process from inside.

## Consequences
- Experiments 1, 2 and 4 are not run in CI and can stop being true unnoticed.
- Not covered: a full disk, a slow or partitioned network, the API dying under load, several workers
  during an outage, and a database outage between a fetch and its save.
