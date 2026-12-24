import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import FIXTURES, count_rows, query

from source_monitor import db
from source_monitor.feed_queue import add_feed


class HeldFeed:
    """Feed whose first request is held until `release` is set; later ones answer at once."""

    def __init__(self) -> None:
        self.requested = threading.Event()
        self.release = threading.Event()
        held = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if not held.requested.is_set():
                    held.requested.set()
                    held.release.wait(timeout=20)
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write((FIXTURES / "releases.atom").read_bytes())
                except OSError:
                    pass  # the worker was killed

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/feed"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def held_feed() -> Iterator[HeldFeed]:
    feed = HeldFeed()
    yield feed
    feed.release.set()
    feed.server.shutdown()
    feed.server.server_close()


@pytest.fixture
def start_worker(db_url: str) -> Iterator[Callable[[], subprocess.Popen]]:
    workers = []

    def start() -> subprocess.Popen:
        code = "import source_monitor; source_monitor.main()"
        worker = subprocess.Popen([sys.executable, "-c", code, "--database-url", db_url, "worker"])
        workers.append(worker)
        return worker

    yield start
    for worker in workers:
        worker.kill()
        worker.wait()


def wait_for_success(db_url):
    give_up_at = time.monotonic() + 10
    while query(db_url, "SELECT last_success_at FROM feeds") == [(None,)]:
        assert time.monotonic() < give_up_at, "feed was never fetched"
        time.sleep(0.05)


def test_feed_of_a_killed_worker_is_retried_without_duplicates(db_url, held_feed, start_worker):
    with db.connect(db_url) as conn:
        add_feed(conn, held_feed.url)
    worker = start_worker()
    assert held_feed.requested.wait(timeout=10)

    worker.kill()
    worker.wait()

    assert count_rows(db_url, "releases") == 0
    [(leased,)] = query(db_url, "SELECT locked_until > now() FROM feeds")
    assert leased
    # Stands in for waiting two minutes.
    query(db_url, "UPDATE feeds SET locked_until = now() RETURNING id")
    start_worker()
    wait_for_success(db_url)
    assert count_rows(db_url, "releases") == 2
    assert count_rows(db_url, "release_versions") == 2


def test_sigterm_lets_the_current_fetch_finish(db_url, held_feed, start_worker):
    with db.connect(db_url) as conn:
        add_feed(conn, held_feed.url)
    worker = start_worker()
    assert held_feed.requested.wait(timeout=10)

    worker.send_signal(signal.SIGTERM)
    time.sleep(0.2)
    assert worker.poll() is None
    held_feed.release.set()

    assert worker.wait(timeout=10) == 0
    assert count_rows(db_url, "releases") == 2
