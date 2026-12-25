"""Failure experiments that need only Postgres. See docs/decisions/011."""

import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from conftest import count_rows, query

from source_monitor import db
from source_monitor.feed_queue import add_feed

INVARIANTS = (Path(__file__).parents[1] / "failure" / "invariants.sql").read_text()
# A real worker, with the watchdog shortened from 90 s.
WORKER = (
    "import source_monitor, source_monitor.worker as w;"
    "w.WATCHDOG_SECONDS = 2; source_monitor.main()"
)


@pytest.fixture
def healthy_feed(db_url: str, feed_server: str) -> str:
    with db.connect(db_url) as conn:
        add_feed(conn, f"{feed_server}/releases.atom")
    return db_url


@pytest.fixture
def workers() -> Iterator[list[subprocess.Popen]]:
    started: list[subprocess.Popen] = []
    yield started
    for worker in started:
        worker.kill()
        worker.wait()


def start_worker(db_url: str, workers: list[subprocess.Popen]) -> subprocess.Popen:
    worker = subprocess.Popen([sys.executable, "-c", WORKER, "--database-url", db_url, "worker"])
    workers.append(worker)
    return worker


def wait_until(db_url: str, sql: str) -> None:
    give_up_at = time.monotonic() + 10
    while not query(db_url, sql)[0][0]:
        assert time.monotonic() < give_up_at, f"never true: {sql}"
        time.sleep(0.05)


def block_one_save(db_url: str, workers: list[subprocess.Popen]) -> int:
    """Run a worker whose save hangs on a locked table, then expire its lease."""
    with psycopg.connect(db_url) as blocker:
        blocker.execute("LOCK TABLE releases")
        exit_code = start_worker(db_url, workers).wait(timeout=15)
    # The dead worker's database session ends only once it gets the lock. Until then it holds the
    # feed row, and no claim can take the feed.
    wait_until(
        db_url,
        "SELECT count(*) = 0 FROM pg_stat_activity WHERE datname = current_database()"
        " AND pid <> pg_backend_pid() AND state <> 'idle'",
    )
    # Stands in for waiting two minutes.
    query(db_url, "UPDATE feeds SET locked_until = now() RETURNING id")
    return exit_code


def violations(db_url: str) -> dict[str, int]:
    return {name: count for name, count in query(db_url, INVARIANTS) if count}


def test_blocked_save_stores_nothing_and_the_retry_succeeds(healthy_feed, workers):
    assert block_one_save(healthy_feed, workers) == -signal.SIGALRM
    assert count_rows(healthy_feed, "releases") == 0

    start_worker(healthy_feed, workers)
    wait_until(healthy_feed, "SELECT last_success_at IS NOT NULL FROM feeds")

    assert query(healthy_feed, "SELECT strikes FROM feeds") == [(0,)]
    assert count_rows(healthy_feed, "releases") == 2
    assert violations(healthy_feed) == {}


def test_six_blocked_saves_in_a_row_kill_a_healthy_feed(healthy_feed, workers):
    """Accepted cost of striking on crashes (007, 008), not a goal."""
    for _ in range(6):
        assert block_one_save(healthy_feed, workers) == -signal.SIGALRM

    worker = start_worker(healthy_feed, workers)
    wait_until(healthy_feed, "SELECT strikes >= 5 FROM feeds")
    time.sleep(0.5)

    assert worker.poll() is None
    assert count_rows(healthy_feed, "releases") == 0
    assert violations(healthy_feed) == {"dead feed": 1}
