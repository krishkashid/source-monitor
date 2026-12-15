"""source-monitor: fetch release feeds into Postgres and serve them. See docs/decisions/002-006.

Exit codes: 0 ok, 1 at least one feed failed, 2 usage or schema error.
"""

import argparse
import logging
import os
from collections.abc import Sequence
from datetime import UTC, datetime

import psycopg

from source_monitor import db
from source_monitor.feed import FeedError, fetch_feed, parse_feed
from source_monitor.migrate import MigrationError, ensure_current, migrate

DEFAULT_FEED = "https://github.com/anthropics/claude-code/releases.atom"

log = logging.getLogger("source_monitor")


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="source-monitor", description=__doc__)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL"),
        help="Postgres URL (default: $DATABASE_URL)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    fetch = commands.add_parser("fetch", help="fetch feeds and store new releases/versions")
    fetch.add_argument(
        "urls", nargs="*", default=[DEFAULT_FEED], metavar="URL", help="Atom feed URL(s)"
    )
    commands.add_parser("migrate", help="apply pending schema migrations")
    serve = commands.add_parser("serve", help="run the read-only HTTP API")
    serve.add_argument("--host", default="127.0.0.1", help="default: %(default)s (no auth: 006)")
    serve.add_argument("--port", type=int, default=8000, help="default: %(default)s")
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("no database: set DATABASE_URL or pass --database-url")
    return args


def _schema_is_current(conn: psycopg.Connection) -> bool:
    try:
        ensure_current(conn)
    except MigrationError as e:
        log.error("schema check failed: %s", e)
        return False
    return True


def _fetch(conn: psycopg.Connection, urls: list[str]) -> int:
    fetched_at = datetime.now(UTC).replace(microsecond=0)
    failed = 0
    for url in urls:
        try:
            entries = parse_feed(fetch_feed(url))
        except FeedError as e:
            failed += 1
            log.error("feed=%s class=%s error=%s msg=%s", url, e.error_class, type(e).__name__, e)
            continue
        result = db.save_entries(conn, entries, fetched_at)
        log.info(
            "feed=%s entries=%d new_releases=%d new_versions=%d",
            url,
            len(entries),
            result.new_releases,
            result.new_versions,
        )
    return 1 if failed else 0


def _migrate(conn: psycopg.Connection) -> int:
    try:
        applied = migrate(conn)
    except MigrationError as e:
        log.error("migrate failed: %s", e)
        return 2
    log.info("migrations applied=%s", applied or "none")
    return 0


def _serve(database_url: str, host: str, port: int) -> int:
    # Imported here so `fetch` and `migrate` don't load the web stack.
    import uvicorn

    from source_monitor.api import create_app

    uvicorn.run(create_app(database_url), host=host, port=port)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    with db.connect(args.database_url) as conn:
        if args.command == "migrate":
            return _migrate(conn)
        if not _schema_is_current(conn):
            return 2
        if args.command == "fetch":
            return _fetch(conn, args.urls)
    return _serve(args.database_url, args.host, args.port)
