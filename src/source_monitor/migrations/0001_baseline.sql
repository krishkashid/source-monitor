-- Schema from docs/decisions/001, with Postgres types from 003.
CREATE TABLE releases (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entry_id      TEXT NOT NULL UNIQUE,
    repo          TEXT NOT NULL,
    tag           TEXT NOT NULL,
    url           TEXT NOT NULL,
    first_seen_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE release_versions (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    release_id    BIGINT NOT NULL REFERENCES releases (id),
    updated_at    TIMESTAMPTZ NOT NULL,
    content       TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    fetched_at    TIMESTAMPTZ NOT NULL,
    UNIQUE (release_id, content_hash)
);
-- deliberately edited
