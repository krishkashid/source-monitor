"""Fetch and parse a GitHub releases Atom feed. See docs/decisions/001 and 002."""

import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

ATOM = "{http://www.w3.org/2005/Atom}"
USER_AGENT = "source-monitor/0.1"
DEFAULT_TIMEOUT = 10.0

_RELEASE_URL = re.compile(r"^https://github\.com/(?P<repo>[^/]+/[^/]+)/releases/tag/(?P<tag>.+)$")


class ErrorClass(StrEnum):
    TRANSIENT = "transient"
    PERMANENT = "permanent"
    UNKNOWN = "unknown"


class FeedError(Exception):
    def __init__(self, error_class: ErrorClass, message: str) -> None:
        super().__init__(message)
        self.error_class = error_class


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


def fetch_feed(url: str, timeout: float = DEFAULT_TIMEOUT) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as e:
        raise FetchError(classify_status(e.code), f"HTTP {e.code} {e.reason}") from e
    # URLError wraps connection failures and some timeouts; TimeoutError covers read timeouts.
    except (urllib.error.URLError, TimeoutError) as e:
        raise FetchError(ErrorClass.TRANSIENT, str(e)) from e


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
    except ET.ParseError as e:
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
