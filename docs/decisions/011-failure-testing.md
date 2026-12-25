# 011: Failure testing

- **Date:** 2026-12-25
- **Status:** proposed (design agreed; experiments not yet run)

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
To be written before the first full run, but after 20 s checks of the scripts. Those showed: with
Postgres stopped, the API answered 503 after 5 s and the worker restarted in a loop; with Postgres
paused, an API request got no answer within the script's 30 s. Both recovered.

| # | Recovers by itself? | How long after the fault ends | Signal, and after how long |
|---|---|---|---|
| 1 | | | |
| 2 | | | |
| 4 | | | |

Experiment 3 has no prediction: its test already states the behaviour.

## Results
Experiment 3 (`tests/test_failures.py`): as expected. A healthy feed is dead after six blocked saves.
Its only signals are `source_monitor_feed_dead`, which no alert rule reads, and `FeedStale` after
3 h. The worker logs nothing when the watchdog kills it.

Experiments 1, 2 and 4: not yet run.

## Alternatives considered
- **A separate crash counter with a higher limit:** fairer to healthy feeds, but needs a migration.
  Decide after the results.
- **Never striking on a crash:** a feed that crashes its worker would be retried forever.
- **A chaos tool (Toxiproxy, Pumba):** `docker compose stop`, `pause` and `kill` cover these cases
  without a new dependency.
- **`docker kill` for experiment 4:** Docker treats it as a manual stop and may not restart the
  container, so the script kills the process from inside.

## Consequences
- Experiments 1, 2 and 4 are not run in CI and can stop being true unnoticed.
- Not covered: a full disk, a slow or partitioned network, the API dying under load, several workers
  during an outage, and a database outage between a fetch and its save.
