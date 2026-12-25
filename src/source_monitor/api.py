"""Read-only HTTP API over stored releases. See docs/decisions/006.

Endpoints are sync, so FastAPI runs them in its thread pool. They take a connection inside the
function body, not through a `yield` dependency: a dependency would hold its connection while the
endpoint waits for a thread, and waiting requests could occupy all the threads.
"""

import base64
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated

import psycopg
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

from source_monitor import metrics, queries
from source_monitor.migrate import MigrationError, ensure_current

POOL_MAX_SIZE = 10
POOL_TIMEOUT = 5.0
DB_WAIT_TIMEOUT = 3.0
CONNECT_TIMEOUT = 3

log = logging.getLogger("source_monitor")


class _BoundedConnection(psycopg.Connection):
    """Gives up on a database that stops answering. See docs/decisions/012.

    `statement_timeout` is enforced by the server, so it cannot cover a hung one. Every query,
    including the pool's check, goes through `wait`, which has no deadline by default.
    """

    def wait(self, gen, *args, **kwargs):
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = DB_WAIT_TIMEOUT
        try:
            return super().wait(gen, *args, **kwargs)
        except psycopg.errors._WaitTimeout:
            # A query is still in flight, so the connection cannot be reused.
            self.pgconn.finish()
            raise psycopg.OperationalError(
                f"no reply from the database within {kwargs['timeout']}s"
            ) from None


class _Model(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Repo(_Model):
    repo: str
    last_fetched_at: datetime


class ReleaseSummary(_Model):
    id: int
    entry_id: str
    repo: str
    tag: str
    url: str
    first_updated_at: datetime
    first_seen_at: datetime
    last_seen_at: datetime


class ReleaseDetail(ReleaseSummary):
    version_id: int
    updated_at: datetime
    content_html: str = Field(
        validation_alias="content", description="Raw third-party HTML: sanitise before rendering."
    )


class ReleasePage(BaseModel):
    items: list[ReleaseSummary]
    next_cursor: str | None


class VersionSummary(_Model):
    id: int
    updated_at: datetime
    fetched_at: datetime
    content_hash: str


class VersionDetail(VersionSummary):
    content_html: str = Field(
        validation_alias="content", description="Raw third-party HTML: sanitise before rendering."
    )


class VersionPage(BaseModel):
    items: list[VersionSummary]
    next_cursor: str | None


Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(description="`next_cursor` of the previous page")]
# Postgres text cannot contain NUL, so reject it here instead of failing in the driver.
Filter = Annotated[str | None, Query(pattern=r"^[^\x00]*$")]


def _encode_cursor(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> str:
    return base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()


def _release_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        timestamp, release_id = _decode_cursor(cursor).split("|")
        first_updated_at = datetime.fromisoformat(timestamp)
        if first_updated_at.tzinfo is None:
            raise ValueError("no time zone")
        return first_updated_at, int(release_id)
    except ValueError as e:
        raise HTTPException(422, "malformed cursor") from e


def _version_cursor(cursor: str) -> int:
    try:
        return int(_decode_cursor(cursor))
    except ValueError as e:
        raise HTTPException(422, "malformed cursor") from e


def _database_unavailable(request: Request, exc: Exception) -> JSONResponse:
    fields = {"path": request.url.path, "error": type(exc).__name__, "msg": str(exc)}
    log.error("database_unavailable", extra={"fields": fields})
    return JSONResponse({"detail": "database unavailable"}, status_code=503)


def create_app(database_url: str) -> FastAPI:
    """Build the app. The caller checks the schema before serving; `/readyz` keeps checking it."""
    pool = ConnectionPool(
        database_url,
        min_size=1,
        max_size=POOL_MAX_SIZE,
        timeout=POOL_TIMEOUT,
        connection_class=_BoundedConnection,
        # Without a limit, replacing a lost connection can hang for minutes.
        kwargs={"autocommit": True, "connect_timeout": CONNECT_TIMEOUT},
        # Discards connections that died while idle, one per attempt with backoff: after a database
        # restart, the first requests can still time out with a 503 (see 006).
        check=ConnectionPool.check_connection,
        open=False,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        pool.open()
        try:
            yield
        finally:
            pool.close()

    app = FastAPI(title="source-monitor", lifespan=lifespan)
    # Covers PoolTimeout, which is an OperationalError.
    app.add_exception_handler(psycopg.OperationalError, _database_unavailable)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> dict[str, str]:
        try:
            with pool.connection() as conn:
                ensure_current(conn)
        except MigrationError as e:
            raise HTTPException(503, f"schema check failed: {e}") from e
        return {"status": "ready"}

    @app.get("/metrics", response_class=PlainTextResponse)
    def get_metrics() -> PlainTextResponse:
        with pool.connection() as conn:
            feeds = queries.list_feed_states(conn)
        return PlainTextResponse(metrics.render(feeds), media_type=metrics.CONTENT_TYPE)

    @app.get("/repos")
    def list_repos() -> list[Repo]:
        with pool.connection() as conn:
            return [Repo.model_validate(r) for r in queries.list_repos(conn)]

    @app.get("/releases")
    def list_releases(
        repo: Filter = None, tag: Filter = None, limit: Limit = 20, cursor: Cursor = None
    ) -> ReleasePage:
        after = None if cursor is None else _release_cursor(cursor)
        with pool.connection() as conn:
            page = queries.list_releases(conn, limit=limit, after=after, repo=repo, tag=tag)
        next_cursor = None
        if page.has_more:
            last = page.items[-1]
            next_cursor = _encode_cursor(f"{last.first_updated_at.isoformat()}|{last.id}")
        return ReleasePage(
            items=[ReleaseSummary.model_validate(r) for r in page.items], next_cursor=next_cursor
        )

    @app.get("/releases/{release_id}")
    def get_release(release_id: int) -> ReleaseDetail:
        with pool.connection() as conn:
            release = queries.get_release(conn, release_id)
        if release is None:
            raise HTTPException(404, "release not found")
        return ReleaseDetail.model_validate(release)

    @app.get("/releases/{release_id}/versions")
    def list_versions(release_id: int, limit: Limit = 20, cursor: Cursor = None) -> VersionPage:
        after = None if cursor is None else _version_cursor(cursor)
        with pool.connection() as conn:
            page = queries.list_versions(conn, release_id, limit=limit, after=after)
        if page is None:
            raise HTTPException(404, "release not found")
        return VersionPage(
            items=[VersionSummary.model_validate(v) for v in page.items],
            next_cursor=_encode_cursor(str(page.items[-1].id)) if page.has_more else None,
        )

    @app.get("/releases/{release_id}/versions/{version_id}")
    def get_version(release_id: int, version_id: int) -> VersionDetail:
        with pool.connection() as conn:
            version = queries.get_version(conn, release_id, version_id)
        if version is None:
            raise HTTPException(404, "version not found")
        return VersionDetail.model_validate(version)

    return app
