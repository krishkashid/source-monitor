-- Registered feeds; each row is also that feed's job. See docs/decisions/007.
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
