-- Last fetch that contained the release. See docs/decisions/004.
ALTER TABLE releases ADD COLUMN last_seen_at TIMESTAMPTZ;
UPDATE releases SET last_seen_at = first_seen_at;
ALTER TABLE releases ALTER COLUMN last_seen_at SET NOT NULL;
