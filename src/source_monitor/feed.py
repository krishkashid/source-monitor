"""Fetch and parse a GitHub releases Atom feed. See docs/decisions/001, 002 and 007."""

import http.client
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from enum import StrEnum

ATOM = "{http://www.w3.org/2005/Atom}"
USER_AGENT = "source-monitor/0.1"
DEFAULT_TIMEOUT = 10.0
FETCH_DEADLINE = 30.0
MAX_FEED_BYTES = 10 * 1024 * 1024
_READ_SIZE = 64 * 1024

_RELEASE_URL = re.compile(r"^https://github\.com/(?P<repo>[^/]+/[^/]+)/releases/tag/(?P<tag>.+)$")


class ErrorClass(StrEnum):
    TRANSIENT = "transient"
    PERMANENT = "permanent"
    UNKNOWN = "unknown"


class FeedError(Exception):
    def __init__(
        self, error_class: ErrorClass, message: str, retry_after: timedelta | None = None
    ) -> None:
        super().__init__(message)
        self.error_class = error_class
        self.retry_after = retry_after


class FetchError(FeedError):
    pass


class ParseError(FeedError):
    def __init__(self, message: str) -> None:
        super().__init__(ErrorClass.UNKNOWN, message)


@dataclass(frozen=True)
class Entry:
    entry_id: str
    repo: str
    tag: str
    url: str
    updated_at: datetime
    content: str


def classify_status(status: int) -> ErrorClass:
    if status in (403, 429) or 500 <= status < 600:
        return ErrorClass.TRANSIENT
    if 400 <= status < 500:
        return ErrorClass.PERMANENT
    return ErrorClass.UNKNOWN


def is_feed_url(url: str) -> bool:
    """True for a well-formed http(s) URL without credentials.

    urllib itself would also open file:// and others. It cannot fetch `user:password@host`, and the
    password would end up in the database and logs.
    """
    try:
        parts = urllib.parse.urlsplit(url)
        _ = parts.port  # raises ValueError if malformed
    except ValueError:
        return False
    printable_ascii = url.isascii() and url.isprintable() and " " not in url
    has_credentials = parts.username is not None or parts.password is not None
    return (
        printable_ascii
        and parts.scheme in ("http", "https")
        and bool(parts.hostname)
        and not has_credentials
    )


def parse_retry_after(value: str | None) -> timedelta | None:
    """Parse a Retry-After header (seconds or an HTTP date); None if absent or invalid."""
    if value is None:
        return None
    try:
        if value.strip().isdigit():
            return timedelta(seconds=int(value))
        delay = parsedate_to_datetime(value) - datetime.now(UTC)
    # TypeError: a date with zone "-0000" parses as naive, which cannot be subtracted.
    except (ValueError, OverflowError, TypeError):
        return None
    return max(delay, timedelta(0))


def fetch_feed(
    url: str,
    timeout: float = DEFAULT_TIMEOUT,
    *,
    deadline: float = FETCH_DEADLINE,
    max_bytes: int = MAX_FEED_BYTES,
) -> bytes:
    """Download a feed. Every failure is raised as FetchError.

    `timeout` limits each socket operation and `deadline` the whole fetch, in seconds. The deadline
    is checked between reads, so a fetch can overrun it by one `timeout`, or by more if the server
    sends its headers slowly. Callers must not rely on it for correctness (007).
    """
    give_up_at = time.monotonic() + deadline
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return _read_body(response, give_up_at, max_bytes)
    except urllib.error.HTTPError as e:
        raise FetchError(
            classify_status(e.code),
            f"HTTP {e.code} {e.reason}",
            parse_retry_after(e.headers.get("Retry-After")),
        ) from e
    # urllib wraps only errors from sending the request in URLError (an OSError). Waiting for and
    # reading the response can raise plain OSError or HTTPException.
    except (OSError, http.client.HTTPException) as e:
        raise FetchError(ErrorClass.TRANSIENT, str(e) or type(e).__name__) from e
    # For example, a host name that cannot be encoded.
    except ValueError as e:
        raise FetchError(ErrorClass.PERMANENT, f"invalid URL: {e}") from e


def _read_body(response: http.client.HTTPResponse, give_up_at: float, max_bytes: int) -> bytes:
    body = bytearray()
    # read1 returns after one socket read; read would block until it had the full amount, so a
    # slow server could hold it past the deadline.
    while chunk := response.read1(_READ_SIZE):
        body += chunk
        if len(body) > max_bytes:
            raise FetchError(ErrorClass.TRANSIENT, f"response larger than {max_bytes} bytes")
        if time.monotonic() > give_up_at:
            raise FetchError(ErrorClass.TRANSIENT, "fetch deadline exceeded")
    # Unlike read, read1 does not raise when the connection closes before Content-Length bytes.
    if response.length:
        raise FetchError(ErrorClass.TRANSIENT, f"truncated: {response.length} bytes missing")
    return bytes(body)


def _required_text(element: ET.Element, tag: str, entry_index: int) -> str:
    child = element.find(ATOM + tag)
    if child is None or not child.text:
        raise ParseError(f"entry {entry_index}: missing <{tag}>")
    return child.text


def _required_timestamp(element: ET.Element, tag: str, entry_index: int) -> datetime:
    text = _required_text(element, tag, entry_index)
    try:
        value = datetime.fromisoformat(text)
    except ValueError as e:
        raise ParseError(f"entry {entry_index}: <{tag}> {text!r} is not a timestamp") from e
    if value.tzinfo is None:
        raise ParseError(f"entry {entry_index}: <{tag}> {text!r} has no time zone")
    return value


def parse_feed(data: bytes) -> list[Entry]:
    """Parse and validate every entry; raise ParseError if any part is invalid (all-or-nothing)."""
    try:
        root = ET.fromstring(data)
    # An unsupported encoding declaration raises LookupError or ValueError instead of ParseError.
    except (ET.ParseError, LookupError, ValueError) as e:
        raise ParseError(f"malformed XML: {e}") from e
    if root.tag != ATOM + "feed":
        raise ParseError(f"root element is {root.tag!r}, expected Atom feed")

    entries = []
    for i, element in enumerate(root.iter(ATOM + "entry")):
        link = element.find(ATOM + "link")
        href = link.get("href", "") if link is not None else ""
        match = _RELEASE_URL.match(href)
        if match is None:
            raise ParseError(f"entry {i}: link {href!r} is not a release URL")
        entries.append(
            Entry(
                entry_id=_required_text(element, "id", i),
                repo=match["repo"],
                tag=match["tag"],
                url=href,
                updated_at=_required_timestamp(element, "updated", i),
                content=_required_text(element, "content", i),
            )
        )
    return entries
