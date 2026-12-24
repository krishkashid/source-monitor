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
# Seconds one claim and fetch may take. Under feed_queue.LEASE, so a stuck worker is gone before
# another one claims its feed.
WATCHDOG_SECONDS = 90

log = logging.getLogger("source_monitor")


def process(conn: psycopg.Connection, claim: Claim) -> bool:
    """Fetch a claimed feed and record the outcome. False if the fetch failed."""
    started = time.monotonic()
    fields = {"feed_id": claim.feed_id, "claim_no": claim.claim_no, "url": claim.url}

    def timed(**extra: object) -> dict[str, object]:
        duration_ms = round((time.monotonic() - started) * 1000)
        return {"fields": {**fields, "duration_ms": duration_ms, **extra}}

    # Names the feed if the watchdog kills the process, which logs nothing itself.
    log.info("fetch_started", extra={"fields": fields})
    try:
        try:
            entries = parse_feed(fetch_feed(claim.url))
        except FeedError as e:
            log.error(
                "fetch_failed",
                extra=timed(error_class=e.error_class, error=type(e).__name__, msg=str(e)),
            )
            feed_queue.fail(conn, claim, e.error_class, str(e), e.retry_after)
            return False
        result = feed_queue.complete(conn, claim, entries)
    except ClaimLost as e:
        # Not a failure: whoever took over the feed records its outcome.
        log.warning("claim_lost", extra=timed(msg=str(e)))
        return True
    log.info(
        "fetch_ok",
        extra=timed(
            entries=len(entries),
            new_releases=result.new_releases,
            new_versions=result.new_versions,
        ),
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
    # The default action kills the process. A Python handler would not run while C code is stuck.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    log.info("worker_started")
    while not stopping:
        signal.alarm(WATCHDOG_SECONDS)
        claim = feed_queue.claim_next(conn)
        if claim is not None:
            process(conn, claim)
        signal.alarm(0)
        if claim is None:
            time.sleep(POLL_INTERVAL)
    log.info("worker_stopped")
