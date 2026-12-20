"""Privacy: a full voice-driven session persists nothing but the audit log."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from livedesk.core.clock import FakeClock
from livedesk.inference.mock import LatencyProfile
from livedesk.runtime import Runtime, RuntimeConfig, VoiceTurn, task_done
from livedesk.safety.audit import verify


@pytest.mark.asyncio
async def test_session_writes_only_the_audit_log_and_it_holds_no_pixels_or_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # anything written relative to the cwd lands here
    audit = tmp_path / "audit.jsonl"
    clock = FakeClock()
    rt = Runtime(
        RuntimeConfig(
            voice=(VoiceTurn(0.3, "search for machine learning courses", 2.2),),
            audit_path=audit, offload=False,
            mock_profile=LatencyProfile(ttft_s=0.4, per_action_s=0.15),
        ),
        clock=clock,
    )  # fmt: skip
    await rt.build()
    rt.stop_when(task_done(rt))
    task = asyncio.create_task(rt.run(max_duration_s=20))
    while not task.done():
        await clock.advance(0.02)
    assert task.result().ok
    assert rt.metrics.counter("observe.frames.received").value > 5  # frames were captured
    assert files_under(tmp_path) == ["audit.jsonl"]
    assert verify(audit).ok
    text = audit.read_text()
    records = [json.loads(line) for line in text.splitlines()]
    assert {r["event"] for r in records} >= {"executed"}
    # Each record is a short description: no image or audio payload, no base64 blob.
    assert max(len(line) for line in text.splitlines()) < 2000
    for marker in ("image", "jpeg", "pixels", "audio", "samples", "/9j/"):
        assert marker not in text.lower(), marker


def files_under(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))
