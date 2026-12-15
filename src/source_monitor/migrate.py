"""Forward-only SQL migration runner. See docs/decisions/004."""

import hashlib
import re
from dataclasses import dataclass
from importlib.resources import files

import psycopg

# Arbitrary constant shared by every runner, so concurrent `migrate` calls serialise.
LOCK_KEY = 4_004_004

_FILENAME = re.compile(r"^(?P<version>\d{4})_(?P<name>\w+)\.sql$")

_BOOTSTRAP = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    checksum   TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


class MigrationError(Exception):
    pass


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


def load_migrations() -> list[Migration]:
    migrations = []
    for path in files("source_monitor").joinpath("migrations").iterdir():
        match = _FILENAME.match(path.name)
        if match is None:
            continue
        migrations.append(
            Migration(int(match["version"]), match["name"], path.read_text(encoding="utf-8"))
        )
    migrations.sort(key=lambda m: m.version)
    versions = [m.version for m in migrations]
    if len(set(versions)) != len(versions):
        raise MigrationError(f"duplicate migration versions: {versions}")
    return migrations


def _applied(conn: psycopg.Connection) -> dict[int, str]:
    exists = conn.execute("SELECT to_regclass('schema_migrations') IS NOT NULL").fetchone()[0]
    if not exists:
        return {}
    return dict(conn.execute("SELECT version, checksum FROM schema_migrations").fetchall())


def _verify_checksums(applied: dict[int, str], migrations: list[Migration]) -> None:
    for m in migrations:
        if m.version in applied and applied[m.version] != m.checksum:
            raise MigrationError(
                f"migration {m.version:04d}_{m.name} was edited after it was applied"
            )


def migrate(conn: psycopg.Connection, migrations: list[Migration] | None = None) -> list[int]:
    """Apply pending migrations in order, each in its own transaction. Return versions applied.

    `conn` must be in autocommit mode: the advisory lock is held across transactions.
    """
    if migrations is None:
        migrations = load_migrations()
    conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))
    try:
        conn.execute(_BOOTSTRAP)
        applied = _applied(conn)
        _verify_checksums(applied, migrations)
        done = []
        for m in migrations:
            if m.version in applied:
                continue
            with conn.transaction():
                conn.execute(m.sql)
                conn.execute(
                    "INSERT INTO schema_migrations (version, name, checksum) VALUES (%s, %s, %s)",
                    (m.version, m.name, m.checksum),
                )
            done.append(m.version)
        return done
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))


def ensure_current(conn: psycopg.Connection, migrations: list[Migration] | None = None) -> None:
    """Raise MigrationError unless the database has exactly the migrations this code ships."""
    if migrations is None:
        migrations = load_migrations()
    applied = _applied(conn)
    _verify_checksums(applied, migrations)
    expected = {m.version for m in migrations}
    if missing := sorted(expected - applied.keys()):
        raise MigrationError(f"database is behind: pending migrations {missing}; run `migrate`")
    if unknown := sorted(applied.keys() - expected):
        raise MigrationError(f"database is ahead of this code: unknown migrations {unknown}")
