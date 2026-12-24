# 007: Feed queue, retries and fencing

- **Date:** 2026-12-15
- **Status:** accepted (supersedes 002, point 2)

## Context
Feeds are fetched by hand, from URLs passed on the command line. Stage 4 runs them on a schedule with
several workers. Earlier decisions left it these problems: retries and dead feeds (002), two workers on
one feed (003), an older fetch saved after a newer one recording a false revert (005), and no way to
tell a failed fetch from one that never ran (006).

## Decision
1. **The feed row is the job.** The only work is "keep this feed fresh", which is state, not a list of
   tasks: a feed that missed five runs needs one fetch. One row per feed makes duplicate jobs
   impossible. Migration `0005` creates:

```sql
CREATE TABLE feeds (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    url             TEXT NOT NULL UNIQUE,
    next_run_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_until    TIMESTAMPTZ,                  -- lease; NULL when nobody holds the feed
    claim_no        BIGINT NOT NULL DEFAULT 0,    -- fencing token: +1 per claim, never reset
    attempts        INTEGER NOT NULL DEFAULT 0,   -- claims since the last success; drives backoff
    strikes         INTEGER NOT NULL DEFAULT 0,   -- evidence that the feed is bad; 5 = dead
    last_success_at TIMESTAMPTZ,
    last_error_at   TIMESTAMPTZ,
    last_error      TEXT
);
```

2. **Claim with a 2-minute lease,** in one statement that commits before the fetch starts. No
   transaction is open during network calls. All queue times use the Postgres clock.

```sql
UPDATE feeds
SET locked_until = now() + interval '2 minutes',
    claim_no = claim_no + 1,
    attempts = attempts + 1,
    strikes = strikes + (locked_until IS NOT NULL)::int  -- expired lease: last worker crashed
WHERE id = (
    SELECT id FROM feeds
    WHERE next_run_at <= now()
      AND (locked_until IS NULL OR locked_until <= now())
      AND strikes < 5
    ORDER BY next_run_at
    LIMIT 1
    FOR UPDATE SKIP LOCKED
)
RETURNING id, url, claim_no, attempts, now() AS claimed_at;
```

3. **Bounded fetches:** 30 s in total and 10 MB per response. The 10 s timeout from 002 applies to each
   socket operation, so it does not limit the whole fetch. Exceeding either limit is a transient failure.
4. **Fencing.** The lease only decides when another worker may try; it does not prove that the first one
   stopped. The first statement of the save transaction is therefore
   `UPDATE feeds ... WHERE id = ? AND claim_no = ?`. Zero rows means the claim was lost: roll back and
   log. One row means the feed row is now locked, so nobody can claim it until `save_entries` commits in
   the same transaction. Recording a failure uses the same check.
5. **`fetched_at` is the claim's `claimed_at`,** not one timestamp per run (replaces 001, point 6).
6. **Outcomes.** Every recorded outcome clears `locked_until`.

| Outcome | Next run | `attempts` | `strikes` |
|---|---|---|---|
| Success | 1 h | 0 | 0 |
| Transient, including 403 and 429 | Backoff, never before `Retry-After` | kept | 0 |
| Unknown (bad XML or Atom) | Backoff | kept | 0 |
| Permanent (404, 410, other 4xx) | 1 h | kept | +1 |
| Worker crashed, nothing recorded | When the lease expires | kept | +1 at the next claim |

   Backoff is 1 min x 2^(attempts - 1), capped at 1 h, with jitter. `Retry-After` is honoured up to 24 h.
7. **Dead feeds:** at 5 strikes the claim query skips the feed. `source-monitor feeds revive URL` resets
   its counters and makes it due. Transient failures never kill a feed, so a long GitHub outage does not.
8. **Commands:** `source-monitor worker` loops over due feeds one at a time and polls every 5 s when idle.
   Run more processes for more concurrency. `source-monitor feeds add URL` registers a feed.
   `source-monitor fetch [URL...]` ignores `next_run_at` but takes a claim like a worker, and skips a feed
   that is leased. It accepts registered feeds only; with no URL it fetches all live ones. Only http(s)
   URLs can be registered, because `urllib` also opens `file://`.
9. **Stopping:** on SIGTERM or SIGINT a worker finishes its current feed, then exits. A database error or
   a bug stops it with a traceback (002, point 7), so something must restart it.

## Alternatives considered
- **Separate `jobs` table:** gives run history and other kinds of job, but needs a scheduler,
  deduplication and cleanup. Nothing uses them yet.
- **Redis or Celery:** new infrastructure for a load that one Postgres table handles.
- **Hold a transaction open during the fetch:** less code, and a killed worker frees the row at once. But
  the crash also rolls back the attempt count, so a feed that crashes its worker is retried forever.
- **Fence on `locked_until > now()`:** after a second worker claims, the first one sees the new lease and
  passes.
- **Fence on a worker id:** cannot tell an old claim from a new one by the same id.
- **Check the claim before the save transaction:** another worker can claim between check and write.
- **One failure counter:** after an outage it is already high, so a single 404 would kill the feed.
- **Lease renewal (heartbeat):** unnecessary while fetches take seconds.

## Consequences
- A feed can be fetched twice at once if a worker outlives its lease. Only the latest claim can save.
- Only the latest outcome is stored. Run history is in the logs until Stage 5 adds metrics.
- Alerts will need their own table.
- The fence is per feed, not per release. A renamed repo registered under both URLs is two feeds writing
  the same releases, so a false revert is still possible. Accepted: rare.
- A feed with permanently invalid XML is retried hourly forever, visible only as an old
  `last_success_at`.
- Crashes caused by our own bug also add strikes and can kill healthy feeds, which need a manual revive.
  The claim that records the fifth strike still runs, so a crashing feed gets six attempts.
- Backoff is per feed, although GitHub rate limits probably affect all feeds together. Revisit in Stage 6.
- A "fetch now" request during a running fetch is skipped, not queued.
- Nothing restarts a stopped worker until Stage 5 adds Docker. Its stop timeout must exceed a fetch, or
  each deploy costs the feed being fetched a strike.
- `fetch` has no built-in default feed any more: it must be registered once with `feeds add`.
