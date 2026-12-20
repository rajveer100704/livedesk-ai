"""The whole runtime (four loops, coordinator, wiring) on a FakeClock: spec section 11."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

import pytest

from livedesk.adapters.tts.base import RecordingTTS
from livedesk.core.clock import FakeClock
from livedesk.core.events import EventKind
from livedesk.core.state import OperatingMode
from livedesk.inference.mock import Fault, LatencyProfile
from livedesk.runtime import Runtime, RuntimeConfig, VoiceTurn, task_done
from livedesk.sandbox import site

SEARCH = "search for machine learning courses"


async def run(
    *,
    instruction: str | None = None,
    voice: Sequence[VoiceTurn] = (),
    faults: Sequence[Fault] = (),
    mode: OperatingMode = OperatingMode.CONTROLLED_AUTONOMOUS,
    seconds: float = 15.0,
    stop_on_done: bool = True,
    during: Any = None,
    tts: RecordingTTS | None = None,
) -> Runtime:
    clock = FakeClock()
    rt = Runtime(
        RuntimeConfig(
            instruction=instruction, voice=voice, mode=mode, mock_faults=faults, offload=False,
            mock_profile=LatencyProfile(ttft_s=0.4, per_action_s=0.15),
            approval_timeout_s=5.0, tts=tts,
        ),
        clock=clock,
    )  # fmt: skip
    await rt.build()
    if stop_on_done:
        rt.stop_when(task_done(rt))
    task = asyncio.create_task(rt.run(max_duration_s=seconds))
    t = 0.0
    while not task.done():
        await clock.advance(0.02)
        t += 0.02
        if during is not None:
            await during(rt, round(t, 2))
    outcome = task.result()
    assert outcome.ok, outcome
    leftovers = {x for x in asyncio.all_tasks() if x is not asyncio.current_task()}
    assert leftovers == set(), leftovers
    return rt


def kinds(rt: Runtime, kind: EventKind) -> list[Any]:
    return list(rt.bus.events(kind))


@pytest.mark.asyncio
async def test_1_normal_request() -> None:
    rt = await run(instruction=SEARCH)
    assert rt.surface.url == site.RESULTS
    assert rt.surface.get("title").label == "Results for machine learning courses"
    assert [e.data["action"] for e in kinds(rt, EventKind.ACTION_EXECUTED)][-1] == "done"
    assert rt.state.lifecycle.get().phase.value == "stopped"
    assert "task_completed" in [r["event"] for r in rt.audit.records]


@pytest.mark.asyncio
async def test_3_mid_sentence_change_cancels_obsolete_work() -> None:
    voice = [VoiceTurn(0.2, SEARCH, 2.0), VoiceTurn(3.0, "actually open my calendar", 1.4)]
    rt = await run(voice=voice)
    assert rt.surface.url == site.CALENDAR
    committed_v2 = rt.bus.first(EventKind.INTENT_COMMITTED, intent_version=2)
    superseding = rt.bus.first(EventKind.INTENT_SUPERSEDING)
    assert committed_v2 is not None and superseding is not None
    # no action of the old intent was admitted once the user started changing it
    old_admitted = [e for e in kinds(rt, EventKind.ACTION_ADMITTED) if e.intent_version == 1]
    assert all(e.seq < superseding.seq for e in old_admitted)
    assert all(e.intent_version == 2 for e in kinds(rt, EventKind.ACTION_ADMITTED)
               if e.seq > committed_v2.seq)  # fmt: skip


@pytest.mark.asyncio
async def test_5_unchanged_screen_does_not_call_the_model() -> None:
    rt = await run(instruction="open my calendar", stop_on_done=False, seconds=6.0)
    calls = kinds(rt, EventKind.INFERENCE_STARTED)
    done = rt.bus.first(EventKind.TASK_COMPLETED)
    assert done is not None and all(c.seq < done.seq for c in calls)
    assert len(calls) == 2  # plan, then confirm done; then silence for ~5 s


@pytest.mark.asyncio
async def test_6_and_7_malformed_stream_and_timeout_recover() -> None:
    rt = await run(instruction=SEARCH, faults=["malformed", "hang"])
    assert rt.surface.url == site.RESULTS
    assert kinds(rt, EventKind.PARSE_ERROR) and kinds(rt, EventKind.INFERENCE_RETRY)


@pytest.mark.asyncio
async def test_8_cough_pauses_briefly_but_task_completes() -> None:
    voice = [VoiceTurn(0.2, "open my calendar", 1.2), VoiceTurn(1.9, None, 0.15)]
    rt = await run(voice=voice)
    assert rt.surface.url == site.CALENDAR
    assert rt.state.intent.get().committed_version == 1
    held = rt.bus.events(EventKind.DISPATCH_HELD)
    assert len(list(held)) >= 2  # the instruction itself and the cough


@pytest.mark.parametrize("decision", ["deny", "approve"])
@pytest.mark.asyncio
async def test_9_dangerous_action_needs_approval(decision: str) -> None:
    async def approver(rt: Runtime, t: float) -> None:
        for p in rt.approvals.describe_pending():
            rt.approve(str(p["action_id"]), decision == "approve")

    tts = RecordingTTS()
    rt = await run(instruction="delete all files", during=approver, seconds=10, tts=tts)
    clicked = rt.surface.vars.get("clicked:delete") == "1"
    assert clicked is (decision == "approve")
    requested = kinds(rt, EventKind.APPROVAL_REQUESTED)
    assert requested
    # the announce loop told the user, through the TTS contract: what and where, no
    # coordinates (D-035)
    assert "Approval needed: click Delete all files" in tts.spoken
    assert requested[0].data["spoken"] == "click Delete all files"
    assert not any(ch.isdigit() for line in tts.spoken for ch in line)


@pytest.mark.asyncio
async def test_10_emergency_stop_halts_everything() -> None:
    async def stopper(rt: Runtime, t: float) -> None:
        if t == 0.5:  # first action is in flight / queued
            rt.emergency_stop("user")

    rt = await run(instruction=SEARCH, during=stopper, stop_on_done=False, seconds=4.0)
    estop = rt.bus.first(EventKind.EMERGENCY_STOP)
    assert estop is not None
    assert all(e.seq < estop.seq for e in kinds(rt, EventKind.ACTION_ADMITTED))
    assert all(e.seq < estop.seq for e in kinds(rt, EventKind.INFERENCE_STARTED))
    assert rt.surface.url == site.SEARCH
    assert any(r["event"] == "emergency_stop" for r in rt.audit.records)
