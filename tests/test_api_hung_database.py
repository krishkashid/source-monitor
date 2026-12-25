"""The API against a database that stops answering, faked by a TCP proxy that stops forwarding.

The connection stays open and nothing closes it, as with `docker compose pause postgres`.
See docs/decisions/012.
"""

import contextlib
import socket
import threading
import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from source_monitor import api

WAIT = 0.5
POOL_WAIT = 1.0
# Pool wait plus one database wait, with room for a slow CI runner.
BOUND = POOL_WAIT + WAIT + 1.5


class StallingProxy:
    def __init__(self, target: tuple[str, int]) -> None:
        self.target = target
        self.forwarding = threading.Event()
        self.forwarding.set()
        # Freeze when the client sends these bytes, to hang in the middle of a request.
        self.freeze_on: bytes | None = None
        self.accepted = 0
        self._sockets: list[socket.socket] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def freeze(self) -> None:
        self.forwarding.clear()

    def unfreeze(self) -> None:
        self.forwarding.set()

    def close(self) -> None:
        for sock in [self._listener, *self._sockets]:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            sock.close()
        self.forwarding.set()

    def _accept(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                client, _ = self._listener.accept()
                server = socket.create_connection(self.target)
                self.accepted += 1
                self._sockets += [client, server]
                for source, sink, from_client in ((client, server, True), (server, client, False)):
                    threading.Thread(
                        target=self._pipe, args=(source, sink, from_client), daemon=True
                    ).start()

    def _pipe(self, source: socket.socket, sink: socket.socket, from_client: bool) -> None:
        with contextlib.suppress(OSError):
            while data := source.recv(65536):
                if from_client and self.freeze_on and self.freeze_on in data:
                    self.freeze_on = None
                    self.freeze()
                self.forwarding.wait()
                sink.sendall(data)


@pytest.fixture
def proxy(db_url: str) -> Iterator[StallingProxy]:
    params = conninfo_to_dict(db_url)
    proxy = StallingProxy((params.get("host", "localhost"), int(params.get("port", 5432))))
    yield proxy
    proxy.close()


@pytest.fixture
def proxied_url(db_url: str, proxy: StallingProxy) -> str:
    # Unencrypted, so that the proxy can see the queries.
    return make_conninfo(
        db_url, host="127.0.0.1", port=proxy.port, sslmode="disable", gssencmode="disable"
    )


@pytest.fixture(autouse=True)
def short_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "DB_WAIT_TIMEOUT", WAIT)
    monkeypatch.setattr(api, "POOL_TIMEOUT", POOL_WAIT)


@contextlib.contextmanager
def serving(url: str, proxy: StallingProxy) -> Iterator[TestClient]:
    with TestClient(api.create_app(url)) as client:
        try:
            yield client
        finally:
            # Release any stuck request and let it finish: shutting the client down under a
            # running request can deadlock, and a failing test would then never exit.
            proxy.close()
            for thread in threading.enumerate():
                if thread.name == "request":
                    thread.join(10)


@pytest.fixture
def client(proxied_url: str, proxy: StallingProxy) -> Iterator[TestClient]:
    with serving(proxied_url, proxy) as client:
        assert client.get("/repos").status_code == 200
        yield client


def get_within(client: TestClient, seconds: float, path: str = "/repos") -> int:
    """Status of a request, failing the test instead of hanging with it."""
    statuses: list[int] = []
    thread = threading.Thread(
        name="request",
        target=lambda: statuses.append(client.get(path).status_code),
        daemon=True,
    )
    thread.start()
    thread.join(seconds)
    assert statuses, f"no response within {seconds}s"
    return statuses[0]


@pytest.mark.parametrize("path", ["/repos", "/readyz", "/metrics"])
def test_hung_database_gets_503_in_bounded_time(client, proxy, path):
    proxy.freeze()

    for _ in range(2):
        assert get_within(client, BOUND, path) == 503


def test_database_hanging_during_a_query_gets_503(client, proxy):
    proxy.freeze_on = b"max(last_seen_at)"

    assert get_within(client, BOUND) == 503
    assert not proxy.forwarding.is_set(), "the query was never seen"


def test_several_idle_connections_do_not_add_up(proxied_url, proxy, monkeypatch):
    class WarmPool(api.ConnectionPool):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **{**kwargs, "min_size": 4})

    monkeypatch.setattr(api, "ConnectionPool", WarmPool)
    with serving(proxied_url, proxy) as client:
        give_up_at = time.monotonic() + 10
        while proxy.accepted < 4:
            assert time.monotonic() < give_up_at, "pool did not fill"
            time.sleep(0.05)
        proxy.freeze()

        # The last check starts before the pool gives up and may overrun it by one wait.
        assert get_within(client, BOUND) == 503


def test_recovers_once_the_database_answers_again(client, proxy):
    proxy.freeze()
    assert get_within(client, BOUND) == 503

    proxy.unfreeze()

    give_up_at = time.monotonic() + 15
    while get_within(client, BOUND) != 200:
        assert time.monotonic() < give_up_at, "did not recover"
        time.sleep(0.2)
