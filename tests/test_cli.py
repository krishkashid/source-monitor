import logging
from datetime import UTC, datetime

import pytest
from conftest import count_rows, query

from source_monitor import db
from source_monitor.cli import main
from source_monitor.feed_queue import claim_next


def cli(db_url, *args):
    return main(["--database-url", db_url, *args])


def run(feed_server, db_url, fixture):
    url = f"{feed_server}/{fixture}"
    return cli(db_url, "feeds", "add", url) or cli(db_url, "fetch", url)


def test_first_fetch_stores_releases_and_versions(feed_server, db_url):
    assert run(feed_server, db_url, "releases.atom") == 0

    rows = query(db_url, "SELECT entry_id, repo, tag, url FROM releases ORDER BY tag")
    assert rows == [
        (
            "tag:github.com,2008:Repository/937253475/v2.1.345",
            "anthropics/claude-code",
            "v2.1.345",
            "https://github.com/anthropics/claude-code/releases/tag/v2.1.345",
        ),
        (
            "tag:github.com,2008:Repository/937253475/v2.1.346",
            "anthropics/claude-code",
            "v2.1.346",
            "https://github.com/anthropics/claude-code/releases/tag/v2.1.346",
        ),
    ]
    assert count_rows(db_url, "release_versions") == 2


def test_stores_unescaped_html_content(feed_server, db_url):
    run(feed_server, db_url, "releases.atom")

    [(content,)] = query(
        db_url,
        "SELECT content FROM release_versions v JOIN releases r ON r.id = v.release_id"
        " WHERE r.tag = 'v2.1.345'",
    )
    assert content.startswith("<h2>What's changed</h2>")


def test_refetch_without_changes_adds_no_rows(feed_server, db_url):
    run(feed_server, db_url, "releases.atom")

    assert run(feed_server, db_url, "releases.atom") == 0

    assert count_rows(db_url, "releases") == 2
    assert count_rows(db_url, "release_versions") == 2


def test_edited_content_adds_new_version_only_for_that_release(feed_server, db_url):
    run(feed_server, db_url, "releases.atom")

    assert run(feed_server, db_url, "releases_edited.atom") == 0

    per_tag = dict(
        query(
            db_url,
            "SELECT r.tag, count(DISTINCT v.content_hash) FROM releases r"
            " JOIN release_versions v ON v.release_id = r.id GROUP BY r.tag",
        )
    )
    assert per_tag == {"v2.1.345": 1, "v2.1.346": 2}


def test_reverted_content_becomes_latest_version_again(feed_server, db_url):
    for fixture in ("releases.atom", "releases_edited.atom", "releases.atom", "releases.atom"):
        assert run(feed_server, db_url, fixture) == 0

    hashes = [
        content_hash
        for (content_hash,) in query(
            db_url,
            "SELECT v.content_hash FROM release_versions v JOIN releases r ON r.id = v.release_id"
            " WHERE r.tag = 'v2.1.346' ORDER BY v.id",
        )
    ]
    assert len(hashes) == 3
    assert hashes[0] == hashes[2] != hashes[1]


def test_updated_timestamp_alone_does_not_create_version(feed_server, db_url):
    run(feed_server, db_url, "releases.atom")

    run(feed_server, db_url, "releases_updated_only.atom")

    assert count_rows(db_url, "release_versions") == 2


def logged(caplog, event):
    """Fields of the only log record for this event."""
    [record] = [r for r in caplog.records if r.getMessage() == event]
    return record.fields


def test_malformed_xml_writes_nothing_and_fails(feed_server, db_url, caplog):
    with caplog.at_level(logging.ERROR):
        assert run(feed_server, db_url, "malformed.atom") == 1

    assert count_rows(db_url, "releases") == 0
    assert count_rows(db_url, "release_versions") == 0
    assert logged(caplog, "fetch_failed")["error_class"] == "unknown"


def test_entry_missing_content_rejects_whole_feed(feed_server, db_url, caplog):
    with caplog.at_level(logging.ERROR):
        assert run(feed_server, db_url, "missing_content.atom") == 1

    assert count_rows(db_url, "releases") == 0
    assert "missing <content>" in logged(caplog, "fetch_failed")["msg"]


def test_http_404_logged_as_permanent_and_fails(feed_server, db_url, caplog):
    url = f"{feed_server}/does-not-exist.atom"

    with caplog.at_level(logging.ERROR):
        assert run(feed_server, db_url, "does-not-exist.atom") == 1

    assert count_rows(db_url, "releases") == 0
    failure = logged(caplog, "fetch_failed")
    assert failure["error_class"] == "permanent"
    assert failure["url"] == url


def test_one_failing_feed_does_not_stop_others(feed_server, db_url):
    for fixture in ("does-not-exist.atom", "releases.atom"):
        cli(db_url, "feeds", "add", f"{feed_server}/{fixture}")

    assert cli(db_url, "fetch") == 1
    assert count_rows(db_url, "releases") == 2


def test_refetch_updates_last_seen_but_not_first_seen(feed_server, db_url):
    run(feed_server, db_url, "releases.atom")
    old = datetime(2020, 1, 1, tzinfo=UTC)
    query(
        db_url, "UPDATE releases SET first_seen_at = %s, last_seen_at = %s RETURNING id", (old, old)
    )

    run(feed_server, db_url, "releases.atom")

    rows = query(db_url, "SELECT first_seen_at, last_seen_at FROM releases")
    assert len(rows) == 2
    for first_seen, last_seen in rows:
        assert first_seen == old
        assert last_seen > old


def test_edit_does_not_change_first_updated_at(feed_server, db_url):
    sql = "SELECT tag, first_updated_at FROM releases ORDER BY tag"
    run(feed_server, db_url, "releases.atom")
    before = query(db_url, sql)

    run(feed_server, db_url, "releases_edited.atom")

    assert before[1] == ("v2.1.346", datetime(2026, 12, 11, 19, 54, 56, tzinfo=UTC))
    assert query(db_url, sql) == before


def test_timestamps_stored_as_utc_instants(feed_server, db_url):
    run(feed_server, db_url, "releases.atom")

    [(updated_at,)] = query(
        db_url,
        "SELECT v.updated_at FROM release_versions v JOIN releases r ON r.id = v.release_id"
        " WHERE r.tag = 'v2.1.346'",
    )
    assert updated_at == datetime(2026, 12, 11, 19, 54, 56, tzinfo=UTC)


def test_fetch_refuses_unmigrated_database(feed_server, empty_schema_url, caplog):
    with caplog.at_level(logging.ERROR):
        assert run(feed_server, empty_schema_url, "releases.atom") == 2

    assert "database is behind" in logged(caplog, "schema_check_failed")["msg"]


def test_migrate_command_then_fetch_succeeds(feed_server, empty_schema_url):
    assert main(["--database-url", empty_schema_url, "migrate"]) == 0

    assert run(feed_server, empty_schema_url, "releases.atom") == 0
    assert count_rows(empty_schema_url, "releases") == 2


def test_fetch_rejects_unregistered_url_without_fetching_anything(feed_server, db_url):
    registered = f"{feed_server}/releases.atom"
    cli(db_url, "feeds", "add", registered)

    assert cli(db_url, "fetch", registered, f"{feed_server}/other.atom") == 2

    assert count_rows(db_url, "releases") == 0


def test_fetch_without_registered_feeds_is_an_error(db_url):
    assert cli(db_url, "fetch") == 2


def test_fetch_skips_a_feed_another_worker_holds(feed_server, db_url, caplog):
    cli(db_url, "feeds", "add", f"{feed_server}/releases.atom")
    with db.connect(db_url) as conn:
        assert claim_next(conn) is not None

    assert cli(db_url, "fetch") == 0

    assert count_rows(db_url, "releases") == 0
    assert "skipped" in caplog.text


def test_dead_feed_is_fetched_again_only_after_revive(feed_server, db_url):
    url = f"{feed_server}/releases.atom"
    cli(db_url, "feeds", "add", url)
    # Dead after a crash: the expired lease is still set.
    query(
        db_url,
        "UPDATE feeds SET strikes = 5, locked_until = now() - interval '1 day' RETURNING id",
    )

    assert cli(db_url, "fetch", url) == 1
    assert count_rows(db_url, "releases") == 0

    assert cli(db_url, "feeds", "revive", url) == 0
    assert query(db_url, "SELECT strikes, locked_until FROM feeds") == [(0, None)]
    assert cli(db_url, "fetch", url) == 0
    assert count_rows(db_url, "releases") == 2


def test_revive_rejects_unregistered_feed(db_url):
    assert cli(db_url, "feeds", "revive", "https://example.com/feed") == 2


def test_adding_a_feed_twice_keeps_one(db_url):
    for _ in range(2):
        assert cli(db_url, "feeds", "add", "https://example.com/feed") == 0

    assert count_rows(db_url, "feeds") == 1


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/hosts",
        "example.com/feed",
        "https://",
        "https://example.com:port/feed",
        "https://example.com/a b",
        "https://example.com/caf\u00e9",
    ],
)
def test_add_rejects_invalid_urls(db_url, url):
    assert cli(db_url, "feeds", "add", url) == 2

    assert count_rows(db_url, "feeds") == 0
