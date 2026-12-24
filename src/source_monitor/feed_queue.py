"""Claim due feeds and record the outcome of each fetch. See docs/decisions/007.

Connections must be in autocommit mode: a claim has to be committed before its fetch starts.
"""

import random
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg
from psycopg.rows import class_row

from source_monitor import db
from source_monitor.feed import Entry, ErrorClass

LEASE = timedelta(minutes=2)
FETCH_INTERVAL = timedelta(hours=1)
BACKOFF_BASE = timedelta(minutes=1)
BACKOFF_MAX = timedelta(hours=1)
RETRY_AFTER_MAX = timedelta(hours=24)
MAX_STRIKES = 5


@dataclass(frozen=True)
class Claim:
    feed_id: int
    url: str
    claim_no: int
    attempts: int
    claimed_at: datetime


class ClaimLost(Exception):
    """The lease expired and another worker claimed the feed, so this outcome was not recorded."""


def add_feed(conn: psycopg.Connection, url: str) -> bool:
    """Register a feed, due immediately. False if it was already registered."""
    cur = conn.execute("INSERT INTO feeds (url) VALUES (%s) ON CONFLICT (url) DO NOTHING", (url,))
    return cur.rowcount == 1


def revive_feed(conn: psycopg.Connection, url: str) -> bool:
    """Clear a feed's failure counters and make it due now. False if it is not registered."""
    cur = conn.execute(
        # An expired lease is cleared so that the next claim does not count it as a new strike.
        "UPDATE feeds SET attempts = 0, strikes = 0, next_run_at = now(),"
        " locked_until = CASE WHEN locked_until > now() THEN locked_until END WHERE url = %s",
        (url,),
    )
    return cur.rowcount == 1


def list_feeds(conn: psycopg.Connection) -> dict[str, bool]:
    """Every registered URL, mapped to whether the feed is live (not dead)."""
    rows = conn.execute("SELECT url, strikes < %s FROM feeds ORDER BY id", (MAX_STRIKES,))
    return dict(rows.fetchall())


def claim_next(conn: psycopg.Connection) -> Claim | None:
    """Lease the feed that has been due longest, or return None if no live feed is due."""
    return _claim(conn, "next_run_at <= now()", ())


def claim_feed(conn: psycopg.Connection, url: str) -> Claim | None:
    """Lease this feed even if it is not due. None if it is leased, dead or not registered."""
    return _claim(conn, "url = %s", (url,))


def _claim(conn: psycopg.Connection, condition: str, params: tuple[str, ...]) -> Claim | None:
    return (
        conn.cursor(row_factory=class_row(Claim))
        .execute(
            # A lease still set at claim time has expired: its worker crashed, which is a strike.
            "UPDATE feeds SET locked_until = now() + %s, claim_no = claim_no + 1,"
            " attempts = attempts + 1, strikes = strikes + (locked_until IS NOT NULL)::int"
            f" WHERE id = (SELECT id FROM feeds WHERE {condition}"
            " AND (locked_until IS NULL OR locked_until <= now()) AND strikes < %s"
            " ORDER BY next_run_at LIMIT 1 FOR UPDATE SKIP LOCKED"
            ") RETURNING id AS feed_id, url, claim_no, attempts, now() AS claimed_at",
            (LEASE, *params, MAX_STRIKES),
        )
        .fetchone()
    )


def complete(conn: psycopg.Connection, claim: Claim, entries: list[Entry]) -> db.SaveResult:
    """Save the fetched entries and schedule the next run, atomically. Raises ClaimLost."""
    with conn.transaction():
        # Must come first: it checks the claim and locks the feed row, so nobody can claim the feed
        # until the entries are committed.
        cur = conn.execute(
            "UPDATE feeds SET locked_until = NULL, attempts = 0, strikes = 0,"
            " last_success_at = now(), next_run_at = now() + %s WHERE id = %s AND claim_no = %s",
            (FETCH_INTERVAL, claim.feed_id, claim.claim_no),
        )
        _require_claim(cur, claim)
        return db.save_entries(conn, entries, claim.claimed_at)


def fail(
    conn: psycopg.Connection,
    claim: Claim,
    error_class: ErrorClass,
    message: str,
    retry_after: timedelta | None = None,
) -> None:
    """Record a failed fetch and schedule the retry. Raises ClaimLost."""
    permanent = error_class is ErrorClass.PERMANENT
    delay = FETCH_INTERVAL if permanent else _backoff(claim.attempts)
    if error_class is ErrorClass.TRANSIENT and retry_after is not None:
        delay = max(delay, min(retry_after, RETRY_AFTER_MAX))
    cur = conn.execute(
        "UPDATE feeds SET locked_until = NULL, strikes = CASE WHEN %s THEN strikes + 1 ELSE 0 END,"
        " last_error_at = now(), last_error = %s, next_run_at = now() + %s"
        " WHERE id = %s AND claim_no = %s",
        # Servers control parts of the message, and Postgres text cannot contain NUL.
        (permanent, message.replace("\x00", ""), delay, claim.feed_id, claim.claim_no),
    )
    _require_claim(cur, claim)


def _require_claim(cur: psycopg.Cursor, claim: Claim) -> None:
    if cur.rowcount == 0:
        raise ClaimLost(f"feed {claim.url}: claim {claim.claim_no} was superseded")


def _backoff(attempts: int) -> timedelta:
    # The exponent is capped because a feed can fail for months and timedelta would overflow.
    delay = min(BACKOFF_BASE * 2 ** min(attempts - 1, 10), BACKOFF_MAX)
    return delay * random.uniform(0.5, 1.0)
