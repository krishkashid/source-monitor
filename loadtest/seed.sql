-- 10,000 feeds and 1,000,000 old releases for a fresh load test database. Run from the root:
--   docker compose -f compose.yaml -f loadtest/compose.load.yaml exec -T postgres \
--     psql -U source_monitor -d source_monitor < loadtest/seed.sql
-- No feed is due afterwards: schedule.sql starts a run.
\set ON_ERROR_STOP on
BEGIN;

DO $$
BEGIN
    -- Only the load test database has this extension, so this cannot fill the development one.
    IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements') THEN
        RAISE EXCEPTION 'not a load test database';
    END IF;
    IF EXISTS (SELECT 1 FROM feeds) OR EXISTS (SELECT 1 FROM releases) THEN
        RAISE EXCEPTION 'database is not empty: run `down -v` first';
    END IF;
END $$;

INSERT INTO feeds (url, next_run_at)
SELECT 'http://fakefeed:8100/feed/' || n, now() + interval '100 years'
FROM generate_series(1, 10000) AS n;

-- 100 releases per feed, older than anything the fake server serves, under tags it never uses.
-- Inserted oldest first across all feeds, as they would have arrived.
INSERT INTO releases
    (entry_id, repo, tag, url, first_updated_at, first_seen_at, last_seen_at)
SELECT
    format('tag:github.com,2008:Repository/%s/old-%s', n, k),
    'loadtest/feed-' || n,
    'old-' || k,
    format('https://github.com/loadtest/feed-%s/releases/tag/old-%s', n, k),
    published, published, published
FROM generate_series(1, 10000) AS n
CROSS JOIN generate_series(1, 100) AS k
CROSS JOIN LATERAL (
    SELECT timestamptz '2026-01-01Z' - k * interval '1 day' - n * interval '1 second' AS published
) AS p
ORDER BY published;

-- 2 kB of hex per body, so that Postgres cannot compress the table down to almost nothing.
CREATE TEMP TABLE bodies ON COMMIT DROP AS
SELECT b, string_agg(md5(b || ':' || i), '' ORDER BY i) AS body
FROM generate_series(0, 99) AS b
CROSS JOIN generate_series(1, 62) AS i
GROUP BY b;

INSERT INTO release_versions (release_id, updated_at, content, content_hash, fetched_at)
SELECT
    r.id, r.first_updated_at, c.content,
    encode(sha256(convert_to(c.content, 'UTF8')), 'hex'), r.first_seen_at
FROM releases r
JOIN bodies ON bodies.b = r.id % 100
CROSS JOIN LATERAL (SELECT r.entry_id || ' ' || bodies.body AS content) AS c
ORDER BY r.id;

COMMIT;
ANALYZE;

SELECT
    (SELECT count(*) FROM feeds) AS feeds,
    (SELECT count(*) FROM releases) AS releases,
    (SELECT count(*) FROM release_versions) AS versions,
    pg_size_pretty(pg_database_size(current_database())) AS size;
