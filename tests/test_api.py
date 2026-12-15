import base64
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from source_monitor import api, db
from source_monitor.api import create_app
from source_monitor.cli import main
from source_monitor.feed import Entry

T0 = datetime(2026, 1, 1, tzinfo=UTC)
UNREACHABLE = "postgresql://u:p@127.0.0.1:9/nope"


@pytest.fixture
def client(db_url: str) -> Iterator[TestClient]:
    with TestClient(create_app(db_url)) as test_client:
        yield test_client


def save(db_url, tag, *, content="x", updated_at=T0, fetched_at=T0):
    entry = Entry(f"o/r/{tag}", "o/r", tag, f"https://example/{tag}", updated_at, content)
    with db.connect(db_url) as conn:
        db.save_entries(conn, [entry], fetched_at)


def release_id(client, tag):
    [release] = client.get("/releases", params={"tag": tag}).json()["items"]
    return release["id"]


def encode(text):
    return base64.urlsafe_b64encode(text.encode()).decode()


def test_following_cursors_returns_every_release_once(client, db_url):
    for i in range(5):
        save(db_url, f"v{i}", updated_at=T0 + timedelta(days=i // 2))

    seen, cursor = [], None
    while True:
        params = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        page = client.get("/releases", params=params).json()
        seen += [r["tag"] for r in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break

    assert seen == ["v4", "v3", "v2", "v1", "v0"]


def test_lists_omit_content(client, db_url):
    save(db_url, "v1")
    rid = release_id(client, "v1")

    for path in ("/releases", f"/releases/{rid}/versions"):
        [item] = client.get(path).json()["items"]
        assert not {"content", "content_html"} & item.keys()


def test_release_detail_returns_current_html(client, db_url):
    for content in ("<p>A</p>", "<p>B</p>", "<p>A</p>"):
        save(db_url, "v1", content=content)

    body = client.get(f"/releases/{release_id(client, 'v1')}").json()

    assert body["content_html"] == "<p>A</p>"
    assert body["entry_id"] == "o/r/v1"
    assert "content" not in body


def test_version_history_links_to_each_version(client, db_url):
    for content in ("A", "B", "C"):
        save(db_url, "v1", content=content)
    path = f"/releases/{release_id(client, 'v1')}/versions"

    first = client.get(path, params={"limit": 2}).json()
    second = client.get(path, params={"limit": 2, "cursor": first["next_cursor"]}).json()

    versions = first["items"] + second["items"]
    contents = [client.get(f"{path}/{v['id']}").json()["content_html"] for v in versions]
    assert contents == ["C", "B", "A"]
    assert second["next_cursor"] is None


def test_version_of_another_release_is_404(client, db_url):
    save(db_url, "v1")
    save(db_url, "v2")
    other = client.get(f"/releases/{release_id(client, 'v2')}").json()["version_id"]

    assert client.get(f"/releases/{release_id(client, 'v1')}/versions/{other}").status_code == 404


@pytest.mark.parametrize(
    "path",
    ["/releases/999", "/releases/999/versions", "/releases/999/versions/1", f"/releases/{10**30}"],
)
def test_unknown_release_is_404(client, path):
    assert client.get(path).status_code == 404


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"tag": "a\x00b"},
        {"cursor": "!"},
        {"cursor": "é"},
        {"cursor": ""},
        {"cursor": encode("no separator")},
        {"cursor": encode("yesterday|1")},
        {"cursor": encode("2026-01-01T00:00:00|1")},
        {"cursor": encode("2026-01-01T00:00:00+00:00|x")},
    ],
)
def test_invalid_list_parameters_are_422(client, params):
    assert client.get("/releases", params=params).status_code == 422


def test_invalid_version_cursor_is_422(client, db_url):
    save(db_url, "v1")
    path = f"/releases/{release_id(client, 'v1')}/versions"

    assert client.get(path, params={"cursor": encode("x")}).status_code == 422


def test_repos_report_last_fetch(client, db_url):
    save(db_url, "v1", fetched_at=T0)
    save(db_url, "v1", fetched_at=T0 + timedelta(days=1))

    [repo] = client.get("/repos").json()

    assert repo["repo"] == "o/r"
    assert datetime.fromisoformat(repo["last_fetched_at"]) == T0 + timedelta(days=1)


def test_healthy_and_ready_with_current_schema(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200


def test_unmigrated_database_is_healthy_but_not_ready(empty_schema_url):
    with TestClient(create_app(empty_schema_url)) as client:
        assert client.get("/healthz").status_code == 200
        response = client.get("/readyz")

    assert response.status_code == 503
    assert "database is behind" in response.json()["detail"]


def test_unreachable_database_is_healthy_but_returns_503(monkeypatch):
    monkeypatch.setattr(api, "POOL_TIMEOUT", 0.2)
    with TestClient(create_app(UNREACHABLE)) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 503
        assert client.get("/releases").status_code == 503


def test_serve_refuses_unmigrated_database(empty_schema_url):
    assert main(["--database-url", empty_schema_url, "serve"]) == 2
