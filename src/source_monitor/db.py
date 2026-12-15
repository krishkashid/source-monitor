"""Postgres storage for releases and content versions. See docs/decisions/001, 003, 005, 006."""

import hashlib
from dataclasses import dataclass
from datetime import datetime

import psycopg

from source_monitor.feed import Entry


@dataclass(frozen=True)
class SaveResult:
    new_releases: int
    new_versions: int


def connect(url: str) -> psycopg.Connection:
    """Autocommit connection: writes must use an explicit `conn.transaction()` block."""
    return psycopg.connect(url, autocommit=True)


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def save_entries(
    conn: psycopg.Connection, entries: list[Entry], fetched_at: datetime
) -> SaveResult:
    """Write all entries in one transaction. Idempotent: unchanged content adds no rows.

    Calls must be in fetch order: saving an older fetch after a newer one records a false revert.
    """
    new_releases = new_versions = 0
    with conn.transaction():
        for entry in entries:
            cur = conn.execute(
                "INSERT INTO releases"
                " (entry_id, repo, tag, url, first_updated_at, first_seen_at, last_seen_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (entry_id) DO NOTHING",
                (
                    entry.entry_id,
                    entry.repo,
                    entry.tag,
                    entry.url,
                    entry.updated_at,
                    fetched_at,
                    fetched_at,
                ),
            )
            new_releases += cur.rowcount
            # Locks the release row, so the latest-version check below cannot race another writer.
            (release_id,) = conn.execute(
                "UPDATE releases SET last_seen_at = %s WHERE entry_id = %s RETURNING id",
                (fetched_at, entry.entry_id),
            ).fetchone()
            new_hash = content_hash(entry.content)
            latest = conn.execute(
                "SELECT content_hash FROM release_versions WHERE release_id = %s"
                " ORDER BY id DESC LIMIT 1",
                (release_id,),
            ).fetchone()
            if latest == (new_hash,):
                continue
            conn.execute(
                "INSERT INTO release_versions"
                " (release_id, updated_at, content, content_hash, fetched_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (release_id, entry.updated_at, entry.content, new_hash, fetched_at),
            )
            new_versions += 1
    return SaveResult(new_releases, new_versions)
