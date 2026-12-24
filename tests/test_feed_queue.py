from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import psycopg
import pytest
from conftest import count_rows, query

from source_monitor import db
from source_monitor.feed import Entry, ErrorClass
from source_monitor.feed_queue import ClaimLost, claim_next, complete, fail

T0 = datetime(2026, 1, 1, tzinfo=UTC)
URL = "https://example/feed"


@pytest.fixture
def conn(db_url: str) -> Iterator[psycopg.Connection]:
    with db.connect(db_url) as connection:
        yield connection


def add_feed(conn, url=URL, due_ago=timedelta(0)):
    conn.execute("INSERT INTO feeds (url, next_run_at) VALUES (%s, now() - %s)", (url, due_ago))


def expire_lease(conn):
    conn.execute("UPDATE feeds SET locked_until = now() - interval '1 second'")


def make_due(conn):
    conn.execute("UPDATE feeds SET next_run_at = now()")


def entry(content):
    return Entry("e1", "o/r", "v1", "https://example/v1", T0, content)


def stored_contents(conn):
    return [c for (c,) in conn.execute("SELECT content FROM release_versions ORDER BY id")]


def retry_delay(conn):
    """Time from the recorded failure to the next run."""
    return conn.execute("SELECT next_run_at - last_error_at FROM feeds").fetchone()[0]


def test_claims_the_longest_due_feed_first(conn):
    add_feed(conn, "recent", due_ago=timedelta(minutes=1))
    add_feed(conn, "oldest", due_ago=timedelta(minutes=9))

    assert [claim_next(conn).url, claim_next(conn).url] == ["oldest", "recent"]


def test_feed_that_is_not_due_is_not_claimed(conn):
    add_feed(conn, due_ago=-timedelta(minutes=1))

    assert claim_next(conn) is None


def test_leased_feed_is_claimable_only_after_the_lease_expires(conn):
    add_feed(conn)
    first = claim_next(conn)

    assert claim_next(conn) is None
    expire_lease(conn)
    assert claim_next(conn).claim_no > first.claim_no


def test_concurrent_workers_never_claim_the_same_feed(conn, db_url):
    workers, feeds = 8, 40
    for i in range(feeds):
        add_feed(conn, f"feed-{i}")
    start = Barrier(workers)

    def work():
        claimed = []
        with db.connect(db_url) as worker_conn:
            start.wait()
            while claim := claim_next(worker_conn):
                claimed.append(claim.url)
        return claimed

    with ThreadPoolExecutor(workers) as pool:
        futures = [pool.submit(work) for _ in range(workers)]
    claimed = [url for future in futures for url in future.result()]

    assert sorted(claimed) == sorted(f"feed-{i}" for i in range(feeds))


def test_complete_saves_entries_and_schedules_the_next_run(conn, db_url):
    add_feed(conn)
    claim = claim_next(conn)

    assert complete(conn, claim, [entry("A")]) == db.SaveResult(1, 1)

    assert stored_contents(conn) == ["A"]
    assert claim_next(conn) is None
    assert query(
        db_url, "SELECT next_run_at - last_success_at, locked_until, attempts FROM feeds"
    ) == [(timedelta(hours=1), None, 0)]
    assert query(db_url, "SELECT fetched_at FROM release_versions") == [(claim.claimed_at,)]


@pytest.mark.parametrize("second_worker_saved", [True, False])
def test_zombie_worker_cannot_save_after_the_feed_is_reclaimed(conn, second_worker_saved):
    add_feed(conn)
    zombie = claim_next(conn)
    expire_lease(conn)
    current = claim_next(conn)
    if second_worker_saved:
        complete(conn, current, [entry("B")])

    with pytest.raises(ClaimLost):
        complete(conn, zombie, [entry("A")])

    if not second_worker_saved:
        complete(conn, current, [entry("B")])
    assert stored_contents(conn) == ["B"]


def test_zombie_worker_cannot_record_a_failure(conn, db_url):
    add_feed(conn)
    zombie = claim_next(conn)
    expire_lease(conn)
    complete(conn, claim_next(conn), [])

    with pytest.raises(ClaimLost):
        fail(conn, zombie, ErrorClass.TRANSIENT, "timeout")

    assert query(db_url, "SELECT last_error FROM feeds") == [(None,)]


def test_late_worker_can_still_save_if_nobody_reclaimed_the_feed(conn):
    add_feed(conn)
    claim = claim_next(conn)
    expire_lease(conn)

    complete(conn, claim, [entry("A")])

    assert stored_contents(conn) == ["A"]


def test_failed_save_leaves_the_claim_open_and_stores_nothing(conn, db_url):
    add_feed(conn)
    claim = claim_next(conn)

    with pytest.raises(psycopg.DataError):
        complete(conn, claim, [entry("A"), entry("\x00")])

    assert count_rows(db_url, "releases") == 0
    assert query(db_url, "SELECT last_success_at, locked_until > now() FROM feeds") == [
        (None, True)
    ]


def test_transient_failures_back_off_up_to_an_hour(conn):
    add_feed(conn)
    delays = []
    for _ in range(12):
        fail(conn, claim_next(conn), ErrorClass.TRANSIENT, "HTTP 503")
        delays.append(retry_delay(conn))
        make_due(conn)

    assert timedelta(seconds=30) <= delays[0] <= timedelta(minutes=1)
    assert timedelta(minutes=2) <= delays[2] <= timedelta(minutes=4)
    assert timedelta(minutes=30) <= delays[-1] <= timedelta(hours=1)


def test_success_resets_backoff(conn):
    add_feed(conn)
    for _ in range(6):
        fail(conn, claim_next(conn), ErrorClass.TRANSIENT, "HTTP 503")
        make_due(conn)
    complete(conn, claim_next(conn), [])
    make_due(conn)

    fail(conn, claim_next(conn), ErrorClass.TRANSIENT, "HTTP 503")

    assert retry_delay(conn) <= timedelta(minutes=1)


@pytest.mark.parametrize(
    ("retry_after", "expected"),
    [(timedelta(hours=3), timedelta(hours=3)), (timedelta(days=365), timedelta(hours=24))],
)
def test_retry_after_delays_the_retry_up_to_a_day(conn, retry_after, expected):
    add_feed(conn)

    fail(conn, claim_next(conn), ErrorClass.TRANSIENT, "HTTP 429", retry_after)

    assert retry_delay(conn) == expected


def test_short_retry_after_does_not_shorten_backoff(conn):
    add_feed(conn)

    fail(conn, claim_next(conn), ErrorClass.TRANSIENT, "HTTP 429", timedelta(seconds=1))

    assert retry_delay(conn) >= timedelta(seconds=30)


def test_feed_dies_after_five_permanent_failures(conn):
    add_feed(conn)
    for _ in range(5):
        fail(conn, claim_next(conn), ErrorClass.PERMANENT, "HTTP 404")
        assert retry_delay(conn) == timedelta(hours=1)
        make_due(conn)

    assert claim_next(conn) is None


@pytest.mark.parametrize("error_class", [ErrorClass.TRANSIENT, ErrorClass.UNKNOWN])
def test_other_failures_never_kill_a_feed_and_clear_strikes(conn, error_class):
    add_feed(conn)
    outcomes = [ErrorClass.PERMANENT] * 4 + [error_class] * 10 + [ErrorClass.PERMANENT] * 4
    for outcome in outcomes:
        fail(conn, claim_next(conn), outcome, "error")
        make_due(conn)

    assert claim_next(conn) is not None


def test_feed_that_keeps_crashing_its_worker_dies_after_six_claims(conn):
    add_feed(conn)
    for _ in range(6):
        assert claim_next(conn) is not None
        expire_lease(conn)

    assert claim_next(conn) is None


def test_error_message_with_nul_is_recorded(conn, db_url):
    add_feed(conn)

    fail(conn, claim_next(conn), ErrorClass.TRANSIENT, "HTTP 500 \x00oops")

    assert query(db_url, "SELECT last_error FROM feeds") == [("HTTP 500 oops",)]
