-- Feed <updated> of the first stored version: the API's stable sort key. See docs/decisions/006.
ALTER TABLE releases ADD COLUMN first_updated_at TIMESTAMPTZ;
UPDATE releases r SET first_updated_at = (
    SELECT v.updated_at FROM release_versions v WHERE v.release_id = r.id ORDER BY v.id LIMIT 1
);
ALTER TABLE releases ALTER COLUMN first_updated_at SET NOT NULL;
CREATE INDEX releases_first_updated_at_id_idx ON releases (first_updated_at, id);
