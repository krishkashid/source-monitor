import logging
import sqlite3

from conftest import count_rows

from source_monitor.cli import main


def run(feed_server, db_path, fixture):
    return main(["--db", str(db_path), f"{feed_server}/{fixture}"])


def test_first_fetch_stores_releases_and_versions(feed_server, db_path):
    assert run(feed_server, db_path, "releases.atom") == 0

    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT entry_id, repo, tag, url FROM releases ORDER BY tag").fetchall()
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
    assert count_rows(db_path, "release_versions") == 2


def test_stores_unescaped_html_content(feed_server, db_path):
    run(feed_server, db_path, "releases.atom")

    with sqlite3.connect(db_path) as conn:
        (content,) = conn.execute(
            "SELECT content FROM release_versions v JOIN releases r ON r.id = v.release_id"
            " WHERE r.tag = 'v2.1.345'"
        ).fetchone()
    assert content.startswith("<h2>What's changed</h2>")


def test_refetch_without_changes_adds_no_rows(feed_server, db_path):
    run(feed_server, db_path, "releases.atom")

    assert run(feed_server, db_path, "releases.atom") == 0

    assert count_rows(db_path, "releases") == 2
    assert count_rows(db_path, "release_versions") == 2


def test_edited_content_adds_new_version_only_for_that_release(feed_server, db_path):
    run(feed_server, db_path, "releases.atom")

    assert run(feed_server, db_path, "releases_edited.atom") == 0

    with sqlite3.connect(db_path) as conn:
        per_tag = dict(
            conn.execute(
                "SELECT r.tag, count(DISTINCT v.content_hash) FROM releases r"
                " JOIN release_versions v ON v.release_id = r.id GROUP BY r.tag"
            ).fetchall()
        )
    assert per_tag == {"v2.1.345": 1, "v2.1.346": 2}


def test_updated_timestamp_alone_does_not_create_version(feed_server, db_path):
    run(feed_server, db_path, "releases.atom")

    run(feed_server, db_path, "releases_updated_only.atom")

    assert count_rows(db_path, "release_versions") == 2


def test_malformed_xml_writes_nothing_and_fails(feed_server, db_path, caplog):
    with caplog.at_level(logging.ERROR):
        assert run(feed_server, db_path, "malformed.atom") == 1

    assert count_rows(db_path, "releases") == 0
    assert count_rows(db_path, "release_versions") == 0
    assert "class=unknown" in caplog.text


def test_entry_missing_content_rejects_whole_feed(feed_server, db_path, caplog):
    with caplog.at_level(logging.ERROR):
        assert run(feed_server, db_path, "missing_content.atom") == 1

    assert count_rows(db_path, "releases") == 0
    assert "missing <content>" in caplog.text


def test_http_404_logged_as_permanent_and_fails(feed_server, db_path, caplog):
    url = f"{feed_server}/does-not-exist.atom"

    with caplog.at_level(logging.ERROR):
        assert main(["--db", str(db_path), url]) == 1

    assert count_rows(db_path, "releases") == 0
    assert "class=permanent" in caplog.text
    assert url in caplog.text


def test_one_failing_feed_does_not_stop_others(feed_server, db_path):
    exit_code = main(
        [
            "--db",
            str(db_path),
            f"{feed_server}/does-not-exist.atom",
            f"{feed_server}/releases.atom",
        ]
    )

    assert exit_code == 1
    assert count_rows(db_path, "releases") == 2
