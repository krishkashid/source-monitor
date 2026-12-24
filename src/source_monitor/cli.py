"""source-monitor: fetch release feeds into Postgres and serve them. See docs/decisions/002-007.

Exit codes: 0 ok, 1 at least one feed failed in `fetch`, 2 usage or schema error.
"""

import argparse
import logging
import os
from collections.abc import Sequence

import psycopg

from source_monitor import db, feed_queue
from source_monitor.feed import is_feed_url
from source_monitor.logs import setup_logging
from source_monitor.migrate import MigrationError, ensure_current, migrate
from source_monitor.worker import process, run_worker

log = logging.getLogger("source_monitor")


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="source-monitor", description=__doc__)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL"),
        help="Postgres URL (default: $DATABASE_URL)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    fetch = commands.add_parser("fetch", help="fetch registered feeds now, due or not")
    fetch.add_argument(
        "urls", nargs="*", metavar="URL", help="registered feed URL(s) (default: all live feeds)"
    )
    commands.add_parser("worker", help="fetch feeds as they become due, until stopped")
    feeds = commands.add_parser("feeds", help="manage registered feeds")
    feed_commands = feeds.add_subparsers(dest="feeds_command", required=True)
    feed_commands.add_parser("add", help="register an Atom feed").add_argument("url")
    feed_commands.add_parser("revive", help="retry a dead feed").add_argument("url")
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
        log.error("schema_check_failed", extra={"fields": {"msg": str(e)}})
        return False
    return True


def _fetch(conn: psycopg.Connection, urls: list[str]) -> int:
    feeds = feed_queue.list_feeds(conn)
    if unknown := [url for url in urls if url not in feeds]:
        log.error(
            "feeds_not_registered", extra={"fields": {"urls": unknown, "hint": "run `feeds add`"}}
        )
        return 2
    urls = urls or [url for url, live in feeds.items() if live]
    if not urls:
        log.error("no_live_feeds", extra={"fields": {"hint": "run `feeds add` or `feeds revive`"}})
        return 2
    failed = 0
    for url in urls:
        if not feeds[url]:
            failed += 1
            log.error("feed_dead", extra={"fields": {"url": url, "hint": "run `feeds revive`"}})
        elif claim := feed_queue.claim_feed(conn, url):
            failed += not process(conn, claim)
        else:
            log.warning(
                "feed_skipped", extra={"fields": {"url": url, "msg": "another worker has it"}}
            )
    return 1 if failed else 0


def _feeds_add(conn: psycopg.Connection, url: str) -> int:
    if not is_feed_url(url):
        # The URL is not echoed: it may hold a password.
        log.error(
            "feed_url_rejected",
            extra={"fields": {"msg": "need an http(s) URL without a user name or password"}},
        )
        return 2
    added = feed_queue.add_feed(conn, url)
    log.info("feed_added" if added else "feed_already_registered", extra={"fields": {"url": url}})
    return 0


def _feeds_revive(conn: psycopg.Connection, url: str) -> int:
    if not feed_queue.revive_feed(conn, url):
        log.error("feed_not_registered", extra={"fields": {"url": url}})
        return 2
    log.info("feed_revived", extra={"fields": {"url": url}})
    return 0


def _migrate(conn: psycopg.Connection) -> int:
    try:
        applied = migrate(conn)
    except MigrationError as e:
        log.error("migrate_failed", extra={"fields": {"msg": str(e)}})
        return 2
    log.info("migrations_applied", extra={"fields": {"versions": applied}})
    return 0


def _serve(database_url: str, host: str, port: int) -> int:
    # Imported here so `fetch` and `migrate` don't load the web stack.
    import uvicorn

    from source_monitor.api import create_app

    # log_config=None leaves uvicorn's loggers to our JSON handler.
    uvicorn.run(create_app(database_url), host=host, port=port, log_config=None)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    setup_logging({"worker": "worker", "serve": "api"}.get(args.command, "cli"))

    with db.connect(args.database_url) as conn:
        if args.command == "migrate":
            return _migrate(conn)
        if not _schema_is_current(conn):
            return 2
        if args.command == "fetch":
            return _fetch(conn, args.urls)
        if args.command == "feeds":
            return (_feeds_add if args.feeds_command == "add" else _feeds_revive)(conn, args.url)
        if args.command == "worker":
            run_worker(conn)
            return 0
    return _serve(args.database_url, args.host, args.port)
