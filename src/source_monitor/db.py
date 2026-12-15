"""Postgres storage for releases and their content versions. See docs/decisions/001 and 003."""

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
    """Write all entries in one transaction. Idempotent: unchanged content adds no rows."""
    new_releases = new_versions = 0
    with conn.transaction():
        for entry in entries:
            cur = conn.execute(
                "INSERT INTO releases (entry_id, repo, tag, url, first_seen_at, last_seen_at)"
                " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (entry_id) DO NOTHING",
                (entry.entry_id, entry.repo, entry.tag, entry.url, fetched_at, fetched_at),
            )
            new_releases += cur.rowcount
            (release_id,) = conn.execute(
                "UPDATE releases SET last_seen_at = %s WHERE entry_id = %s RETURNING id",
                (fetched_at, entry.entry_id),
            ).fetchone()
            cur = conn.execute(
                "INSERT INTO release_versions"
                " (release_id, updated_at, content, content_hash, fetched_at)"
                " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (release_id, content_hash) DO NOTHING",
                (
                    release_id,
                    entry.updated_at,
                    entry.content,
                    content_hash(entry.content),
                    fetched_at,
                ),
            )
            new_versions += cur.rowcount
    return SaveResult(new_releases, new_versions)
