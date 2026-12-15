-- A revert (A -> B -> A) stores A again. See docs/decisions/005.
ALTER TABLE release_versions DROP CONSTRAINT release_versions_release_id_content_hash_key;
-- Replaces the dropped constraint's index, and finds a release's latest version.
CREATE INDEX release_versions_release_id_id_idx ON release_versions (release_id, id);
