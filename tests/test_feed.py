from pathlib import Path

import pytest

from source_monitor.feed import (
    ErrorClass,
    FetchError,
    ParseError,
    classify_status,
    fetch_feed,
    parse_feed,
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


@pytest.mark.parametrize("bad", [b"yesterday", b"2026-12-11T19:54:56"])
def test_entry_with_invalid_or_naive_updated_rejects_feed(bad):
    data = RELEASES.replace(b"2026-12-11T19:54:56Z", bad)

    with pytest.raises(ParseError, match="<updated>"):
        parse_feed(data)
