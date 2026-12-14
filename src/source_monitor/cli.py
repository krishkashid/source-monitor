"""Command-line entry point: fetch feeds into SQLite, exit non-zero if any feed failed."""

import argparse
import logging
import os
from collections.abc import Sequence
from datetime import UTC, datetime

from source_monitor import db
from source_monitor.feed import FeedError, fetch_feed, parse_feed

DEFAULT_FEED = "https://github.com/anthropics/claude-code/releases.atom"
DEFAULT_DB = "source_monitor.db"

log = logging.getLogger("source_monitor")


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="source-monitor", description=__doc__)
    parser.add_argument(
        "urls", nargs="*", default=[DEFAULT_FEED], metavar="URL", help="Atom feed URL(s)"
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("SOURCE_MONITOR_DB", DEFAULT_DB),
        help="SQLite path (default: $SOURCE_MONITOR_DB or ./source_monitor.db)",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    fetched_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = db.connect(args.db)
    failed = 0
    try:
        for url in args.urls:
            try:
                entries = parse_feed(fetch_feed(url))
            except FeedError as e:
                failed += 1
                log.error(
                    "feed=%s class=%s error=%s msg=%s",
                    url,
                    e.error_class,
                    type(e).__name__,
                    e,
                )
                continue
            result = db.save_entries(conn, entries, fetched_at)
            log.info(
                "feed=%s entries=%d new_releases=%d new_versions=%d",
                url,
                len(entries),
                result.new_releases,
                result.new_versions,
            )
    finally:
        conn.close()
    return 1 if failed else 0
