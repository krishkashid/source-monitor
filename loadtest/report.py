"""Summarise the worker logs of a load test run. Run from the root:

    docker compose -f compose.yaml -f loadtest/compose.load.yaml logs --no-log-prefix worker \
        | uv run python loadtest/report.py --minutes 10

The window starts at the first fetch in the input. To leave out an earlier run, such as the warm-up,
pass `--since` to `logs`.
"""

import argparse
import json
import math
import sys
from collections import Counter
from collections.abc import Iterable
from datetime import datetime, timedelta


def parse(lines: Iterable[str]) -> list[dict]:
    """The JSON log lines, oldest first. Anything else, such as Compose warnings, is skipped."""
    events = []
    for line in lines:
        try:
            event = json.loads(line)
            event["ts"] = datetime.fromisoformat(event["ts"])
        except (ValueError, KeyError, TypeError):
            continue
        events.append(event)
    # Logs of several workers arrive one container after another.
    return sorted(events, key=lambda e: e["ts"])


def percentile(ordered: list[int], percent: int) -> int:
    return ordered[math.ceil(len(ordered) * percent / 100) - 1]


def summarise(events: list[dict], minutes: float | None) -> list[tuple[str, str]]:
    start = next((e["ts"] for e in events if e["event"] == "fetch_started"), None)
    if start is None:
        sys.exit("no fetches in the input")
    end = events[-1]["ts"]
    short = False
    if minutes is not None:
        limit = start + timedelta(minutes=minutes)
        short = end < limit
        end = min(end, limit)
    window = [e for e in events if start <= e["ts"] <= end]

    finished = [e for e in window if e["event"] in ("fetch_ok", "fetch_failed")]
    if not finished:
        sys.exit("no finished fetches in the window")
    seconds = (end - start).total_seconds()
    durations = sorted(e["duration_ms"] for e in finished)
    errors = Counter(e["error_class"] for e in finished if e["event"] == "fetch_failed")
    claims_lost = sum(e["event"] == "claim_lost" for e in window)
    # Over the whole input: a worker starts before the first fetch, so before the window.
    lifecycle = Counter(e["event"] for e in events)

    return [
        ("window start", start.isoformat(timespec="seconds")),
        ("window", f"{seconds:.0f} s" + (" (input ends early)" if short else "")),
        ("fetches", str(len(finished))),
        ("fetches/s", f"{len(finished) / seconds:.2f}" if seconds else "-"),
        ("failed", ", ".join(f"{n} {name}" for name, n in sorted(errors.items())) or "0"),
        ("p50", f"{percentile(durations, 50)} ms"),
        ("p95", f"{percentile(durations, 95)} ms"),
        ("max", f"{durations[-1]} ms"),
        ("claims lost", str(claims_lost)),
        # More starts than workers, or any crash, means a worker died.
        ("worker starts", str(lifecycle["worker_started"])),
        ("crashes", str(lifecycle["crashed"])),
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--minutes", type=float, help="only the first N minutes of fetching")
    args = parser.parse_args()
    for name, value in summarise(parse(sys.stdin), args.minutes):
        print(f"{name:<14} {value}")


if __name__ == "__main__":
    main()
