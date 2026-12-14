# 001: Release identity and edit history

- **Date:** 2026-12-14
- **Status:** accepted

## Context
The GitHub releases Atom feed returns the latest entries on every fetch. The same release
appears across many fetches, and its notes can be edited after publication (`<updated>`
changes). The feed has no `<published>` field. We need to avoid duplicates and decide what
happens on edits.

## Decision
1. **Identity:** the Atom `<id>` (`entry_id`) identifies a release. It embeds GitHub's numeric
   repository id, so it survives repo renames.
2. **History:** keep every distinct version of a release's content; never overwrite.
3. **Two tables**, because a unique `entry_id` and multiple versions cannot live in one table:

```sql
CREATE TABLE releases (
    id            INTEGER PRIMARY KEY,
    entry_id      TEXT NOT NULL UNIQUE,
    repo          TEXT NOT NULL,
    tag           TEXT NOT NULL,
    url           TEXT NOT NULL,
    first_seen_at TEXT NOT NULL          -- substitute for missing <published>
);

CREATE TABLE release_versions (
    id            INTEGER PRIMARY KEY,
    release_id    INTEGER NOT NULL REFERENCES releases(id),
    updated_at    TEXT NOT NULL,         -- feed <updated>
    content       TEXT NOT NULL,         -- raw HTML as received
    content_hash  TEXT NOT NULL,         -- sha256 of content
    fetched_at    TEXT NOT NULL,
    UNIQUE (release_id, content_hash)
);
```

4. **Change detection:** a new version row is written only when `content_hash` differs from
   all stored versions of that release. `<updated>` alone is not trusted: it can change without
   content changing.

## Alternatives considered
- **`repo` + `tag` as key:** readable, but breaks if the repo is renamed.
- **Single table, overwrite on edit:** simpler, but loses the edit history we want to analyze.
- **Single table, no unique key, one row per fetch:** stores huge amounts of duplicate data
  and pushes deduplication onto every query.

## Consequences
- Re-running a fetch is idempotent: no new rows unless something actually changed.
- "Current" content of a release = its latest version row; queries need a join or a view.
- A tag rename produces a new `entry_id` and is treated as a new release. Accepted: rare.
- `first_seen_at` is only as accurate as our polling frequency.
