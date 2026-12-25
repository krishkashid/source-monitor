"""Fake GitHub releases feeds at /feed/N, so that load tests never touch GitHub.

What a request gets depends only on the seed, the feed and how often that feed was asked before.
Releases live in memory: restarting the server without resetting the database records false reverts.
"""

import argparse
import math
import random
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ENTRIES_PER_FEED = 10
CONTENT_BYTES = 2000
LATENCY_SIGMA = 0.8
# Longer than the worker's socket timeout.
HANG_SECONDS = 15.0
NEW_RELEASE_CHANCE = 0.05
EDIT_CHANCE = 0.05
RETRY_AFTER_SECONDS = 60
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)

_PATH = re.compile(r"^/feed/(\d+)$")


@dataclass
class Feed:
    requests: int = 0
    latest: int = ENTRIES_PER_FEED
    edits: dict[int, int] = field(default_factory=dict)  # release number -> times edited


@dataclass(frozen=True)
class Reply:
    status: int
    delay: float
    body: bytes = b""


class FakeFeeds:
    def __init__(self, seed: int, latency_median: float) -> None:
        self.seed = seed
        self.latency_median = latency_median
        self._feeds: dict[int, Feed] = {}
        self._lock = threading.Lock()

    def reply(self, feed_id: int) -> Reply:
        with self._lock:
            feed = self._feeds.setdefault(feed_id, Feed())
            feed.requests += 1
            rng = random.Random(f"{self.seed}:{feed_id}:{feed.requests}")
            delay = 0.0
            if self.latency_median > 0:
                delay = rng.lognormvariate(math.log(self.latency_median), LATENCY_SIGMA)

            outcome = rng.random()
            if outcome < 0.01:
                return Reply(404, delay)
            if outcome < 0.04:
                return Reply(rng.choice((429, 500)), delay)
            if outcome < 0.05:
                delay = HANG_SECONDS

            if rng.random() < NEW_RELEASE_CHANCE:
                feed.latest += 1
            if rng.random() < EDIT_CHANCE:
                number = rng.randint(feed.latest - ENTRIES_PER_FEED + 1, feed.latest)
                feed.edits[number] = feed.edits.get(number, 0) + 1
            return Reply(200, delay, render(feed_id, feed))


def render(feed_id: int, feed: Feed) -> bytes:
    """The newest releases of one feed, newest first."""
    numbers = range(feed.latest, feed.latest - ENTRIES_PER_FEED, -1)
    entries = "".join(_entry(feed_id, n, feed.edits.get(n, 0)) for n in numbers)
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>'.encode()


def _entry(feed_id: int, number: int, edits: int) -> str:
    updated = EPOCH + timedelta(hours=number, minutes=edits)
    content = f"Release {number}, edit {edits}. ".ljust(CONTENT_BYTES, "x")
    return (
        "<entry>"
        f"<id>tag:github.com,2008:Repository/{feed_id}/v{number}</id>"
        f"<updated>{updated.isoformat()}</updated>"
        f'<link href="https://github.com/loadtest/feed-{feed_id}/releases/tag/v{number}"/>'
        f"<content>{content}</content>"
        "</entry>"
    )


class Server(ThreadingHTTPServer):
    # The default of 5 refuses connections when many workers connect at once.
    request_queue_size = 128

    def __init__(self, address: tuple[str, int], feeds: FakeFeeds) -> None:
        super().__init__(address, Handler)
        self.feeds = feeds


class Handler(BaseHTTPRequestHandler):
    server: Server

    def do_GET(self) -> None:
        match = _PATH.match(self.path)
        if match is None:
            self.send_error(404)
            return
        reply = self.server.feeds.reply(int(match[1]))
        time.sleep(reply.delay)
        try:
            self.send_response(reply.status)
            if reply.status == 429:
                self.send_header("Retry-After", str(RETRY_AFTER_SECONDS))
            self.send_header("Content-Type", "application/atom+xml")
            self.send_header("Content-Length", str(len(reply.body)))
            self.end_headers()
            self.wfile.write(reply.body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client gave up, as intended after a hang

    def log_message(self, format: str, *args: object) -> None:
        pass  # one line per request would slow the server down


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--latency-ms", type=float, default=300, help="median; 0 for none")
    args = parser.parse_args()

    feeds = FakeFeeds(args.seed, args.latency_ms / 1000)
    with Server((args.host, args.port), feeds) as server:
        print(f"fake feeds on http://{args.host}:{args.port}/feed/1", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
