-- What must hold after any failure, once the system has recovered. See docs/decisions/011.
SELECT 'release without a version' AS invariant, count(*) AS violations
FROM releases r
WHERE NOT EXISTS (SELECT 1 FROM release_versions v WHERE v.release_id = r.id)
UNION ALL
SELECT 'version repeats the one before it', count(*)
FROM (
    SELECT content_hash, lag(content_hash) OVER (PARTITION BY release_id ORDER BY id) AS previous
    FROM release_versions
) t
WHERE content_hash = previous
UNION ALL
SELECT 'abandoned lease', count(*)
FROM feeds WHERE locked_until < now() - interval '5 minutes' AND strikes < 5
UNION ALL
SELECT 'dead feed', count(*) FROM feeds WHERE strikes >= 5;
