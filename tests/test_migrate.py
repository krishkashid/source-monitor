import psycopg
import pytest
from conftest import query

from source_monitor.migrate import (
    Migration,
    MigrationError,
    ensure_current,
    load_migrations,
    migrate,
)


def connect(url):
    return psycopg.connect(url, autocommit=True)


def test_applies_all_migrations_in_order_once(empty_schema_url):
    with connect(empty_schema_url) as conn:
        assert migrate(conn) == [1, 2, 3]
        assert migrate(conn) == []

    versions = query(empty_schema_url, "SELECT version FROM schema_migrations ORDER BY version")
    assert versions == [(1,), (2,), (3,)]


def test_ensure_current_rejects_unmigrated_database(empty_schema_url):
    with connect(empty_schema_url) as conn, pytest.raises(MigrationError, match="behind"):
        ensure_current(conn)


def test_ensure_current_accepts_fully_migrated_database(empty_schema_url):
    with connect(empty_schema_url) as conn:
        migrate(conn)
        ensure_current(conn)


def test_ensure_current_rejects_database_ahead_of_code(empty_schema_url):
    with connect(empty_schema_url) as conn:
        migrate(conn)
        with pytest.raises(MigrationError, match="ahead"):
            ensure_current(conn, load_migrations()[:1])


def test_edited_applied_migration_is_refused(empty_schema_url):
    original = Migration(1, "t", "CREATE TABLE t (id INT)")
    edited = Migration(1, "t", "CREATE TABLE t (id BIGINT)")
    with connect(empty_schema_url) as conn:
        migrate(conn, [original])
        with pytest.raises(MigrationError, match="edited"):
            migrate(conn, [edited])


def test_failed_migration_leaves_no_partial_schema(empty_schema_url):
    good = Migration(1, "good", "CREATE TABLE a (id INT)")
    bad = Migration(2, "bad", "CREATE TABLE b (id INT); SELECT 1 / 0")
    with connect(empty_schema_url) as conn, pytest.raises(psycopg.errors.DivisionByZero):
        migrate(conn, [good, bad])

    assert query(empty_schema_url, "SELECT version FROM schema_migrations") == [(1,)]
    assert query(empty_schema_url, "SELECT to_regclass('b')") == [(None,)]


def test_last_seen_migration_backfills_existing_rows(empty_schema_url):
    baseline, last_seen = load_migrations()[:2]
    with connect(empty_schema_url) as conn:
        migrate(conn, [baseline])
        conn.execute(
            "INSERT INTO releases (entry_id, repo, tag, url, first_seen_at)"
            " VALUES ('e', 'o/r', 'v1', 'u', '2026-01-01T00:00:00Z')"
        )
        migrate(conn, [baseline, last_seen])

    assert query(empty_schema_url, "SELECT last_seen_at = first_seen_at FROM releases") == [(True,)]
