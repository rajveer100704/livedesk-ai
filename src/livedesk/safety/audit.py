"""Append-only, hash-chained audit log (ARCHITECTURE §7).

Each record is one JSON line holding ``prev`` (the SHA-256 of the previous line) and
its own ``hash`` (the SHA-256 of the canonical record without ``hash``). Editing,
inserting or deleting a line breaks the chain, and :func:`verify` reports the first
bad line. This makes tampering **evident**. It does not **prevent** it: someone who
rewrites the whole file can recompute the chain. That is the honest claim.

Privacy: callers pass action *descriptions* (typed text is truncated by
``describe``), never images or audio.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, NamedTuple

from livedesk.core.clock import Clock

GENESIS = "0" * 64


def _digest(record: dict[str, Any]) -> str:
    canonical = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


class AuditLog:
    def __init__(self, clock: Clock, path: Path | None = None, *, session_id: str = "") -> None:
        self._clock = clock
        self._path = path
        self._session = session_id
        self.records: list[dict[str, Any]] = []
        self._prev = GENESIS
        self._fh = None
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size:
                ok, bad, last = verify(path)
                if not ok:
                    raise ValueError(f"existing audit log {path} is corrupt at line {bad}")
                self._prev = last
            self._fh = open(path, "a", encoding="utf-8")  # noqa: SIM115 - long-lived handle

    def append(self, event: str, **fields: Any) -> dict[str, Any]:
        record: dict[str, Any] = {
            "seq": len(self.records) + 1,
            "t_ns": self._clock.now_ns(),
            "session": self._session,
            "event": event,
            **fields,
            "prev": self._prev,
        }
        record["hash"] = _digest(record)
        self._prev = record["hash"]
        self.records.append(record)
        if self._fh is not None:
            self._fh.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")
            self._fh.flush()
            os.fsync(self._fh.fileno())
        return record

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None


class VerifyResult(NamedTuple):
    ok: bool
    first_bad_line: int | None
    last_hash: str


def verify(path: Path) -> VerifyResult:
    prev = GENESIS
    with open(path, encoding="utf-8") as fh:
        for i, line in enumerate(fh, start=1):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                return VerifyResult(False, i, prev)
            claimed = rec.pop("hash", None)
            if rec.get("prev") != prev or claimed != _digest(rec):
                return VerifyResult(False, i, prev)
            prev = claimed
    return VerifyResult(True, None, prev)
