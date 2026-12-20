"""Structured logging on the standard library (no structlog; D-014 amended).

``configure_logging`` installs a JSON-lines formatter on the root logger. The
:class:`RedactingFilter` makes sure secrets and payloads never reach log output:

* ``extra`` fields whose key looks secret (``api_key``, ``token``, ``authorization``,
  ``password``, ``secret``, ``cookie``) are replaced with ``"[REDACTED]"``.
* ``bytes``/``bytearray``/``memoryview`` values (frames, audio) are replaced with
  ``"[N bytes]"``.
* Long strings are capped.
* Values matching ``sk-...``-style API keys inside messages are masked.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from typing import Any, Final, TextIO

SECRET_KEY = re.compile(r"(api[_-]?key|token|authorization|password|secret|cookie)", re.I)
SECRET_VALUE = re.compile(r"\b(sk-[A-Za-z0-9_\-]{8,})")
MAX_LEN: Final = 2048
_STANDARD = frozenset(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}


def _scrub(key: str, value: Any) -> Any:
    if SECRET_KEY.search(key):
        return "[REDACTED]"
    if isinstance(value, bytes | bytearray | memoryview):
        return f"[{len(value)} bytes]"
    if isinstance(value, str):
        value = SECRET_VALUE.sub("[REDACTED]", value)
        return value if len(value) <= MAX_LEN else value[:MAX_LEN] + "…"
    if isinstance(value, int | float | bool) or value is None:
        return value
    return _scrub(key, repr(value))


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in list(vars(record).items()):
            if key not in _STANDARD:
                setattr(record, key, _scrub(key, value))
        if isinstance(record.msg, str):
            record.msg = SECRET_VALUE.sub("[REDACTED]", record.msg)
        if record.args:
            record.args = (
                tuple(_scrub("arg", a) for a in record.args)
                if isinstance(record.args, tuple)
                else record.args
            )
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": round(record.created, 6),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _STANDARD and not key.startswith("_"):
                out[key] = value
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def configure_logging(
    level: str = "INFO", stream: TextIO | None = None, fmt: str = "json"
) -> logging.Handler:
    """Install a redacting handler on the root logger: JSON lines, or ``fmt="text"``."""
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(
        JsonFormatter() if fmt != "text"
        else logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )  # fmt: skip
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(level)
    return handler
