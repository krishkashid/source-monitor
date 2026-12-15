from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from source_monitor import db, queries
from source_monitor.feed import Entry

T0 = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def conn(db_url: str) -> Iterator[psycopg.Connection]:
    with db.connect(db_url) as connection:
        yield connection


def save(conn, tag, *, repo="o/r", updated_at=T0, content="x", fetched_at=T0):
    entry = Entry(f"{repo}/{tag}", repo, tag, f"https://example/{tag}", updated_at, content)
    db.save_entries(conn, [entry], fetched_at)


def release_id(conn, tag):
    [release] = queries.list_releases(conn, limit=10, tag=tag).items
    return release.id


def tags(page):
    return [release.tag for release in page.items]


def next_page(conn, page, limit):
    last = page.items[-1]
    return queries.list_releases(conn, limit=limit, after=(last.first_updated_at, last.id))


def test_releases_are_listed_newest_first_regardless_of_insert_order(conn):
    save(conn, "new", updated_at=T0 + timedelta(days=2))
    save(conn, "old", updated_at=T0)
    save(conn, "mid", updated_at=T0 + timedelta(days=1))

    assert tags(queries.list_releases(conn, limit=10)) == ["new", "mid", "old"]


def test_paging_through_tied_timestamps_returns_each_release_once(conn):
    for i in range(5):
        save(conn, f"v{i}")

    page = queries.list_releases(conn, limit=2)
    seen = tags(page)
    while page.has_more:
        page = next_page(conn, page, 2)
        seen += tags(page)

    assert seen == ["v4", "v3", "v2", "v1", "v0"]


def test_release_added_between_pages_does_not_shift_next_page(conn):
    for i in range(4):
        save(conn, f"v{i}", updated_at=T0 + timedelta(days=i))
    first = queries.list_releases(conn, limit=2)

    save(conn, "v4", updated_at=T0 + timedelta(days=4))

    assert tags(first) == ["v3", "v2"]
    assert tags(next_page(conn, first, 2)) == ["v1", "v0"]


def test_exactly_full_last_page_has_no_more(conn):
    save(conn, "v0")
    save(conn, "v1")

    assert not queries.list_releases(conn, limit=2).has_more


def test_filters_by_repo_and_tag(conn):
    save(conn, "v1", repo="a/a")
    save(conn, "v1", repo="b/b")
    save(conn, "v2", repo="a/a")

    page = queries.list_releases(conn, limit=10, repo="a/a", tag="v1")

    assert [(r.repo, r.tag) for r in page.items] == [("a/a", "v1")]


def test_release_detail_has_current_content_after_revert(conn):
    for content in ("A", "B", "A"):
        save(conn, "v1", content=content)

    release = queries.get_release(conn, release_id(conn, "v1"))

    assert release.content == "A"
    newest = queries.list_versions(conn, release.id, limit=1).items[0]
    assert release.version_id == newest.id


def test_versions_are_paged_newest_first(conn):
    for content in ("A", "B", "C"):
        save(conn, "v1", content=content)
    rid = release_id(conn, "v1")

    first = queries.list_versions(conn, rid, limit=2)
    second = queries.list_versions(conn, rid, limit=2, after=first.items[-1].id)

    contents = [queries.get_version(conn, rid, v.id).content for v in [*first.items, *second.items]]
    assert contents == ["C", "B", "A"]
    assert first.has_more
    assert not second.has_more


def test_version_of_another_release_is_not_found(conn):
    save(conn, "v1")
    save(conn, "v2")
    other = queries.get_release(conn, release_id(conn, "v2"))

    assert queries.get_version(conn, release_id(conn, "v1"), other.version_id) is None


def test_unknown_release_is_not_found(conn):
    assert queries.get_release(conn, 999) is None
    assert queries.list_versions(conn, 999, limit=10) is None


def test_repos_report_most_recent_fetch(conn):
    later = T0 + timedelta(days=1)
    save(conn, "v1", repo="a/a", fetched_at=T0)
    save(conn, "v2", repo="a/a", fetched_at=later)
    save(conn, "v1", repo="b/b", fetched_at=T0)

    assert queries.list_repos(conn) == [queries.Repo("a/a", later), queries.Repo("b/b", T0)]
