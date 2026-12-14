"""SQLite storage for releases and their content versions. Schema from docs/decisions/001."""

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from source_monitor.feed import Entry

SCHEMA = """
CREATE TABLE IF NOT EXISTS releases (
    id            INTEGER PRIMARY KEY,
    entry_id      TEXT NOT NULL UNIQUE,
    repo          TEXT NOT NULL,
    tag           TEXT NOT NULL,
    url           TEXT NOT NULL,
    first_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS release_versions (
    id            INTEGER PRIMARY KEY,
    release_id    INTEGER NOT NULL REFERENCES releases(id),
    updated_at    TEXT NOT NULL,
    content       TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    fetched_at    TEXT NOT NULL,
    UNIQUE (release_id, content_hash)
);
"""


@dataclass(frozen=True)
class SaveResult:
    new_releases: int
    new_versions: int


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def save_entries(conn: sqlite3.Connection, entries: list[Entry], fetched_at: str) -> SaveResult:
    """Write all entries in one transaction. Idempotent: unchanged content adds no rows."""
    new_releases = new_versions = 0
    with conn:
        for entry in entries:
            cur = conn.execute(
                "INSERT INTO releases (entry_id, repo, tag, url, first_seen_at)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT (entry_id) DO NOTHING",
                (entry.entry_id, entry.repo, entry.tag, entry.url, fetched_at),
            )
            new_releases += cur.rowcount
            (release_id,) = conn.execute(
                "SELECT id FROM releases WHERE entry_id = ?", (entry.entry_id,)
            ).fetchone()
            cur = conn.execute(
                "INSERT INTO release_versions"
                " (release_id, updated_at, content, content_hash, fetched_at)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT (release_id, content_hash) DO NOTHING",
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
