"""Feed state in the Prometheus text format. See docs/decisions/008."""

from source_monitor.queries import FeedState

CONTENT_TYPE = "text/plain; version=0.0.4"


def render(feeds: list[FeedState]) -> str:
    labelled = [(f'{{url="{_escape(feed.url)}"}}', feed) for feed in feeds]
    lines = [
        *_gauge(
            "source_monitor_feed_last_success_timestamp_seconds",
            "Unix time of the last successful fetch, 0 if never.",
            [(label, feed.last_success) for label, feed in labelled],
        ),
        *_gauge(
            "source_monitor_feed_dead",
            "1 if the feed is dead and needs `feeds revive`.",
            [(label, int(feed.dead)) for label, feed in labelled],
        ),
        *_gauge(
            "source_monitor_oldest_overdue_age_seconds",
            "How long the most overdue live feed has been due.",
            [("", max((feed.overdue_seconds for feed in feeds), default=0))],
        ),
    ]
    return "\n".join(lines) + "\n"


def _gauge(name: str, help_text: str, samples: list[tuple[str, float]]) -> list[str]:
    return [
        f"# HELP {name} {help_text}",
        f"# TYPE {name} gauge",
        *(f"{name}{labels} {value}" for labels, value in samples),
    ]


def _escape(label_value: str) -> str:
    return label_value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
