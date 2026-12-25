-- Start a run: set when each feed is due, clear failure state and reset query timings.
--   docker compose -f compose.yaml -f loadtest/compose.load.yaml exec -T postgres \
--     psql -U source_monitor -d source_monitor -v mode=drain < loadtest/schedule.sql
-- drain: every feed is due now. spread: due times are spread evenly over the next hour.
\set ON_ERROR_STOP on
\if :{?mode}
\else
    \set mode missing
\endif
SELECT set_config('loadtest.mode', :'mode', false) \g /dev/null

DO $$
BEGIN
    IF current_setting('loadtest.mode') NOT IN ('drain', 'spread') THEN
        RAISE EXCEPTION 'pass -v mode=drain or -v mode=spread';
    END IF;
    IF EXISTS (SELECT 1 FROM feeds WHERE url NOT LIKE 'http://fakefeed:%') THEN
        RAISE EXCEPTION 'not a load test database';
    END IF;
END $$;

UPDATE feeds SET
    attempts = 0, strikes = 0, locked_until = NULL,
    next_run_at = now() + CASE current_setting('loadtest.mode')
        -- A microsecond apart, so that every run claims in the same order.
        WHEN 'drain' THEN (id - 10000) * interval '1 microsecond'
        -- 7919 is prime, so this visits every slot of the hour once, in a mixed order.
        ELSE (id * 7919 % 10000) * interval '360 milliseconds'
    END;

SELECT pg_stat_statements_reset() \g /dev/null
SELECT
    count(*) FILTER (WHERE next_run_at <= now()) AS due_now,
    count(*) FILTER (WHERE next_run_at <= now() + interval '15 minutes') AS due_in_15_min,
    count(*) AS feeds
FROM feeds;
