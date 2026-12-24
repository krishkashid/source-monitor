# 001: Release identity and edit history

- **Date:** 2026-12-14
- **Status:** accepted (amended 2026-12-14, pre-implementation clarifications; point 4 superseded by 005, point 6 by 007)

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

5. **Field sources:** `repo` and `tag` are parsed from the entry link
   `https://github.com/{owner}/{repo}/releases/tag/{tag}`. `content` is the `<content>` text after
   XML unescaping (the HTML itself), hashed as UTF-8 with no normalisation.
6. **Timestamps:** ISO 8601 UTC (`2026-12-14T10:06:25Z`). One timestamp per run is used for both
   `fetched_at` and `first_seen_at`.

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
- A revert (A -> B -> A) records nothing for the return to A: `UNIQUE (release_id, content_hash)`
  already holds A. History shows which versions existed, not the order they were live.
- Title edits are not captured: only `<content>` is versioned.
- `repo` is a snapshot from first sight and goes stale after a rename (identity is unaffected).
- No normalisation before hashing: if GitHub re-renders HTML (e.g. rewritten image URLs) without
  an edit, that shows up as a new version.
- The feed only returns the latest 10 releases. More than 10 releases between runs means the
  older ones are never seen. Polling frequency must stay ahead of release frequency.
- Deleted releases are not detected: nothing records when a release was last seen.
