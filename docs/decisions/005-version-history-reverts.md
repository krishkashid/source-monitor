# 005: Record reverts in version history

- **Date:** 2026-12-15
- **Status:** accepted (supersedes the uniqueness rule in 001, point 4)

## Context
001 stores a version only when its hash differs from *all* stored versions of that release. A
revert (A -> B -> A) therefore records nothing for the return to A. The Stage 3 API serves
"current content" as the latest version, so it would return B while GitHub shows A.

## Decision
1. **Compare with the latest version only.** A row is written when `content_hash` differs from the
   release's latest version. A -> B -> A is stored as three rows.
2. **"Latest" means highest `id`** within a release. `fetched_at` has one-second resolution and can
   tie; `updated_at` comes from the feed and is not trusted (001).
3. **Migration `0003`** drops `UNIQUE (release_id, content_hash)` and adds an index on
   `(release_id, id)`, because the dropped constraint also provided the only index on `release_id`.
4. **Compare-then-insert runs after `UPDATE releases`, as a separate statement in the same
   transaction.** The update locks the release row, so concurrent writers to it are serialised.
   Under READ COMMITTED each statement takes a new snapshot, so the comparison sees what the
   previous lock holder committed.
5. **No backfill.** The next fetch repairs a missed revert if the release is still in the feed.

## Alternatives considered
- **`releases.current_version_id` pointer:** keeps the constraint and fixes "current", but history
  still hides reverts.
- **Keep 001 as is:** the API would serve wrong content with no sign of it.

## Consequences
- Latest row = current content, and history shows the order in which versions were live.
- Re-running a fetch is still idempotent, but the code guarantees it, not the database. Any writer
  that bypasses `save_entries` can insert duplicates.
- Content is stored again on a revert. If GitHub alternates between two renderings, every flip
  adds a row, without bound.
- Saves must happen in fetch order. If a worker saves an older fetch after a newer one, it records
  a false revert. Safe with one worker; Stage 4 must handle it.
- Reverts missed before this change stay missing for releases no longer in the feed.
