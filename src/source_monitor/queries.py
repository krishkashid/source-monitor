"""Read queries behind the HTTP API. See docs/decisions/005 and 006."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import class_row

from source_monitor.feed_queue import MAX_STRIKES


@dataclass(frozen=True)
class Repo:
    repo: str
    last_fetched_at: datetime


@dataclass(frozen=True)
class ReleaseSummary:
    id: int
    entry_id: str
    repo: str
    tag: str
    url: str
    first_updated_at: datetime
    first_seen_at: datetime
    last_seen_at: datetime


@dataclass(frozen=True)
class ReleaseDetail(ReleaseSummary):
    """A release with its latest version, which is the content live at the last fetch."""

    version_id: int
    updated_at: datetime
    content: str


@dataclass(frozen=True)
class VersionSummary:
    id: int
    updated_at: datetime
    fetched_at: datetime
    content_hash: str


@dataclass(frozen=True)
class VersionDetail(VersionSummary):
    content: str


@dataclass(frozen=True)
class Page[T]:
    items: list[T]
    has_more: bool


_RELEASE_COLUMNS = (
    "r.id, r.entry_id, r.repo, r.tag, r.url, r.first_updated_at, r.first_seen_at, r.last_seen_at"
)
_VERSION_COLUMNS = "v.id, v.updated_at, v.fetched_at, v.content_hash"


def _page[T](rows: list[T], limit: int) -> Page[T]:
    """`rows` was read with LIMIT limit + 1: the extra row only signals another page."""
    return Page(rows[:limit], len(rows) > limit)


def list_repos(conn: psycopg.Connection) -> list[Repo]:
    return (
        conn.cursor(row_factory=class_row(Repo))
        .execute(
            "SELECT repo, max(last_seen_at) AS last_fetched_at"
            " FROM releases GROUP BY repo ORDER BY repo"
        )
        .fetchall()
    )


def list_releases(
    conn: psycopg.Connection,
    *,
    limit: int,
    after: tuple[datetime, int] | None = None,
    repo: str | None = None,
    tag: str | None = None,
) -> Page[ReleaseSummary]:
    """Newest first. `after` is the (first_updated_at, id) of the previous page's last release."""
    conditions = ["TRUE"]
    params: list[Any] = []
    if after is not None:
        conditions.append("(r.first_updated_at, r.id) < (%s, %s)")
        params.extend(after)
    if repo is not None:
        conditions.append("r.repo = %s")
        params.append(repo)
    if tag is not None:
        conditions.append("r.tag = %s")
        params.append(tag)
    rows = (
        conn.cursor(row_factory=class_row(ReleaseSummary))
        .execute(
            f"SELECT {_RELEASE_COLUMNS} FROM releases r WHERE {' AND '.join(conditions)}"
            " ORDER BY r.first_updated_at DESC, r.id DESC LIMIT %s",
            (*params, limit + 1),
        )
        .fetchall()
    )
    return _page(rows, limit)


def get_release(conn: psycopg.Connection, release_id: int) -> ReleaseDetail | None:
    return (
        conn.cursor(row_factory=class_row(ReleaseDetail))
        .execute(
            f"SELECT {_RELEASE_COLUMNS}, v.id AS version_id, v.updated_at, v.content"
            " FROM releases r JOIN release_versions v ON v.release_id = r.id"
            " WHERE r.id = %s ORDER BY v.id DESC LIMIT 1",
            (release_id,),
        )
        .fetchone()
    )


def list_versions(
    conn: psycopg.Connection, release_id: int, *, limit: int, after: int | None = None
) -> Page[VersionSummary] | None:
    """Newest first; None if the release does not exist. `after` is the last version id seen."""
    if conn.execute("SELECT 1 FROM releases WHERE id = %s", (release_id,)).fetchone() is None:
        return None
    condition, params = ("", ()) if after is None else (" AND v.id < %s", (after,))
    rows = (
        conn.cursor(row_factory=class_row(VersionSummary))
        .execute(
            f"SELECT {_VERSION_COLUMNS} FROM release_versions v WHERE v.release_id = %s{condition}"
            " ORDER BY v.id DESC LIMIT %s",
            (release_id, *params, limit + 1),
        )
        .fetchall()
    )
    return _page(rows, limit)


def get_version(conn: psycopg.Connection, release_id: int, version_id: int) -> VersionDetail | None:
    """None if the version does not exist or belongs to another release."""
    return (
        conn.cursor(row_factory=class_row(VersionDetail))
        .execute(
            f"SELECT {_VERSION_COLUMNS}, v.content FROM release_versions v"
            " WHERE v.release_id = %s AND v.id = %s",
            (release_id, version_id),
        )
        .fetchone()
    )


@dataclass(frozen=True)
class FeedState:
    url: str
    last_success: float  # Unix time; 0 if the feed never succeeded
    dead: bool
    overdue_seconds: float  # 0 if not due yet, or dead


def list_feed_states(conn: psycopg.Connection) -> list[FeedState]:
    return (
        conn.cursor(row_factory=class_row(FeedState))
        .execute(
            "SELECT url,"
            " coalesce(extract(epoch FROM last_success_at), 0)::float8 AS last_success,"
            " strikes >= %(max)s AS dead,"
            " CASE WHEN strikes >= %(max)s THEN 0"
            " ELSE greatest(extract(epoch FROM now() - next_run_at), 0) END::float8"
            " AS overdue_seconds"
            " FROM feeds ORDER BY id",
            {"max": MAX_STRIKES},
        )
        .fetchall()
    )
