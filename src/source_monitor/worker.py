"""Fetch claimed feeds, once or in a loop. See docs/decisions/007.

Only feed failures are handled. Anything else (a database error, a bug) stops the process with a
traceback; the lease then expires and the feed is retried.
"""

import logging
import signal
import time
from types import FrameType

import psycopg

from source_monitor import feed_queue
from source_monitor.feed import FeedError, fetch_feed, parse_feed
from source_monitor.feed_queue import Claim, ClaimLost

POLL_INTERVAL = 5.0

log = logging.getLogger("source_monitor")


def process(conn: psycopg.Connection, claim: Claim) -> bool:
    """Fetch a claimed feed and record the outcome. False if the fetch failed."""
    try:
        try:
            entries = parse_feed(fetch_feed(claim.url))
        except FeedError as e:
            log.error(
                "feed=%s class=%s error=%s msg=%s", claim.url, e.error_class, type(e).__name__, e
            )
            feed_queue.fail(conn, claim, e.error_class, str(e), e.retry_after)
            return False
        result = feed_queue.complete(conn, claim, entries)
    except ClaimLost as e:
        # Not a failure: whoever took over the feed records its outcome.
        log.warning("claim lost: %s", e)
        return True
    log.info(
        "feed=%s entries=%d new_releases=%d new_versions=%d",
        claim.url,
        len(entries),
        result.new_releases,
        result.new_versions,
    )
    return True


def run_worker(conn: psycopg.Connection) -> None:
    """Process due feeds until SIGTERM or SIGINT, finishing the current feed first."""
    stopping = False

    def stop(signum: int, frame: FrameType | None) -> None:
        nonlocal stopping
        stopping = True
        # A second signal stops the process at once.
        signal.signal(signum, signal.SIG_DFL)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info("worker started")
    while not stopping:
        claim = feed_queue.claim_next(conn)
        if claim is None:
            time.sleep(POLL_INTERVAL)
        else:
            process(conn, claim)
    log.info("worker stopped")
