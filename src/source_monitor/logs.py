"""JSON logs on stdout, one object per line. See docs/decisions/008.

Log a stable event name as the message and pass details as `extra={"fields": {...}}`.
"""

import json
import logging
import sys
from datetime import UTC, datetime
from types import TracebackType


class JsonFormatter(logging.Formatter):
    def __init__(self, role: str) -> None:
        super().__init__()
        self.role = role

    def format(self, record: logging.LogRecord) -> str:
        line = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "event": record.getMessage(),
            "role": self.role,
            **getattr(record, "fields", {}),
        }
        if record.exc_info:
            line["traceback"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str)


def _log_crash(
    exc_type: type[BaseException], exc: BaseException, traceback: TracebackType | None
) -> None:
    logging.getLogger("source_monitor").critical("crashed", exc_info=(exc_type, exc, traceback))


def setup_logging(role: str) -> None:
    """Send all logs, including libraries' and uncaught exceptions, to stdout as JSON.

    Does nothing if logging is already configured, so an embedding program or pytest keeps its own.
    """
    root = logging.getLogger()
    if root.handlers:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(role))
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    sys.excepthook = _log_crash
