import socket
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import pytest

from source_monitor.feed import (
    ErrorClass,
    FetchError,
    ParseError,
    classify_status,
    fetch_feed,
    parse_feed,
    parse_retry_after,
)

RELEASES = (Path(__file__).parent / "fixtures" / "releases.atom").read_bytes()


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (404, ErrorClass.PERMANENT),
        (410, ErrorClass.PERMANENT),
        (400, ErrorClass.PERMANENT),
        (401, ErrorClass.PERMANENT),
        (403, ErrorClass.TRANSIENT),
        (429, ErrorClass.TRANSIENT),
        (500, ErrorClass.TRANSIENT),
        (503, ErrorClass.TRANSIENT),
        (304, ErrorClass.UNKNOWN),
    ],
)
def test_classify_status(status, expected):
    assert classify_status(status) == expected


def test_connection_refused_is_transient():
    # Port 9 (discard) on localhost is closed on a normal dev machine.
    with pytest.raises(FetchError) as exc_info:
        fetch_feed("http://127.0.0.1:9/feed.atom", timeout=2)

    assert exc_info.value.error_class == ErrorClass.TRANSIENT


@pytest.fixture
def raw_server() -> Iterator[Callable[..., str]]:
    """Serve one connection with the given raw byte chunks, `delay` seconds apart, then close it."""
    listeners = []
    threads = []

    def start(*chunks: bytes, delay: float = 0) -> str:
        listener = socket.create_server(("127.0.0.1", 0))
        listeners.append(listener)

        def serve() -> None:
            conn, _ = listener.accept()
            with conn:
                conn.recv(65536)
                try:
                    for chunk in chunks:
                        conn.sendall(chunk)
                        time.sleep(delay)
                except OSError:
                    pass  # the client gave up, as several tests intend

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        threads.append(thread)
        return f"http://127.0.0.1:{listener.getsockname()[1]}/feed.atom"

    yield start
    for thread in threads:
        thread.join(timeout=5)
    for listener in listeners:
        listener.close()


def fetch_error(url, **kwargs):
    with pytest.raises(FetchError) as exc_info:
        fetch_feed(url, **kwargs)
    return exc_info.value


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(b"", id="closed-before-response"),
        pytest.param(b"garbage\r\n\r\n", id="not-http"),
        pytest.param(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n<feed>", id="truncated"),
        pytest.param(
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n64\r\n<feed>",
            id="truncated-chunked",
        ),
    ],
)
def test_broken_response_is_transient(raw_server, response):
    error = fetch_error(raw_server(response))

    assert error.error_class == ErrorClass.TRANSIENT
    assert str(error)


def test_unencodable_host_is_permanent():
    assert fetch_error(f"http://{'a' * 70}.example/").error_class == ErrorClass.PERMANENT


def test_stalled_body_is_transient(raw_server):
    url = raw_server(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n<feed>", delay=0.5)

    assert fetch_error(url, timeout=0.1).error_class == ErrorClass.TRANSIENT


def test_slow_drip_is_cut_off_at_the_deadline(raw_server):
    # Each byte arrives well within the socket timeout; the whole body would take 5 seconds.
    url = raw_server(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n", *[b"x"] * 100, delay=0.05)

    started = time.monotonic()
    error = fetch_error(url, timeout=2, deadline=0.3)

    assert error.error_class == ErrorClass.TRANSIENT
    assert "deadline" in str(error)
    assert time.monotonic() - started < 2


def test_oversized_response_is_transient(raw_server):
    url = raw_server(b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * 1001)

    error = fetch_error(url, max_bytes=1000)

    assert error.error_class == ErrorClass.TRANSIENT
    assert "larger" in str(error)


def test_response_of_exactly_the_maximum_size_is_accepted(raw_server):
    url = raw_server(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n" + b"x" * 1000)

    assert fetch_feed(url, max_bytes=1000) == b"x" * 1000


def test_rate_limit_error_carries_retry_after(raw_server):
    url = raw_server(b"HTTP/1.1 429 Too Many Requests\r\nRetry-After: 120\r\n\r\n")

    error = fetch_error(url)

    assert error.error_class == ErrorClass.TRANSIENT
    assert error.retry_after == timedelta(seconds=120)


def test_retry_after_http_date_is_relative_to_now():
    in_an_hour = format_datetime(datetime.now(UTC) + timedelta(hours=1), usegmt=True)

    delay = parse_retry_after(in_an_hour)

    assert timedelta(minutes=59) < delay <= timedelta(hours=1)


def test_retry_after_in_the_past_means_no_delay():
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == timedelta(0)


@pytest.mark.parametrize(
    "value", [None, "", "soon", "-5", "9" * 30, "Wed, 21 Oct 2015 07:28:00 -0000"]
)
def test_absent_or_invalid_retry_after_is_ignored(value):
    assert parse_retry_after(value) is None


@pytest.mark.parametrize("bad", [b"yesterday", b"2026-12-11T19:54:56"])
def test_entry_with_invalid_or_naive_updated_rejects_feed(bad):
    data = RELEASES.replace(b"2026-12-11T19:54:56Z", bad)

    with pytest.raises(ParseError, match="<updated>"):
        parse_feed(data)


@pytest.mark.parametrize("encoding", ["no-such-encoding", "utf-7"])
def test_unsupported_xml_encoding_rejects_feed(encoding):
    with pytest.raises(ParseError, match="encoding"):
        parse_feed(f'<?xml version="1.0" encoding="{encoding}"?><feed/>'.encode())
