"""Shared application state: single-writer slices with immutable snapshots (task 1.6).

Ownership (who may write each slice). Enforced by :class:`~livedesk.core.cells.StateCell`,
which hands out exactly one writer:

==============  =====================  ==========================================
Slice           Writer                 Readers
==============  =====================  ==========================================
session         runtime builder        everyone
screen          ObserveLoop            inference, validator, UI
audio           ListenLoop             UI
intent          IntentManager          inference, queue, validator, UI
agent           InferenceLoop          UI, metrics
execution       ExecutionLoop          inference (feedback), UI
safety          SafetyController       execution (admission), UI
lifecycle       Coordinator            UI, CLI
==============  =====================  ==========================================

All slice values are frozen dataclasses. :meth:`AppState.snapshot` reads every cell in
one synchronous block, so the snapshot is consistent (no task can run in between).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import Any

from livedesk.core.cells import StateCell
from livedesk.core.intent import IntentState


class OperatingMode(StrEnum):
    OBSERVE_ONLY = "observe_only"
    APPROVAL = "approval"
    CONTROLLED_AUTONOMOUS = "controlled_autonomous"


class LifecyclePhase(StrEnum):
    CREATED = "created"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"


class InferenceStatus(StrEnum):
    IDLE = "idle"
    RUNNING = "running"
    WAITING_RETRY = "waiting_retry"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class SessionState:
    session_id: str
    started_wall_ns: int
    label: str = ""


@dataclass(frozen=True, slots=True)
class ScreenState:
    capture_active: bool = False
    last_frame_id: int = 0
    last_captured_at_ns: int | None = None
    last_change_frame_id: int = 0
    last_change_score: float = 0.0
    frames_captured: int = 0
    capture_errors: int = 0
    consecutive_errors: int = 0
    faulted: bool = False
    surface_locator: str = ""
    interval_s: float = 0.0


@dataclass(frozen=True, slots=True)
class AudioState:
    mic_active: bool = False
    speech: bool = False
    chunks: int = 0
    overflows: int = 0
    source: str = ""


@dataclass(frozen=True, slots=True)
class AgentState:
    status: InferenceStatus = InferenceStatus.IDLE
    request_id: str | None = None
    intent_version: int | None = None
    frame_id: int | None = None
    requests: int = 0
    suppressed: int = 0
    cancelled: int = 0
    failures: int = 0
    last_error: str | None = None
    last_proposal: str | None = None
    last_ttft_ms: float | None = None
    task_done_version: int | None = None


@dataclass(frozen=True, slots=True)
class ExecutionState:
    queued: int = 0
    in_actuation: tuple[str, ...] = ()  # action ids currently actuating
    awaiting_approval: tuple[str, ...] = ()
    executed: int = 0
    rejected: int = 0
    failed: int = 0
    last_action: str | None = None
    last_result: str | None = None
    last_rejection: str | None = None
    last_latency_ms: float | None = None
    results_seq: int = 0  # increments per finished action (feedback trigger)


@dataclass(frozen=True, slots=True)
class SafetyState:
    mode: OperatingMode = OperatingMode.OBSERVE_ONLY
    estop_latched: bool = False
    estop_reason: str | None = None
    dispatch_blocked: bool = False  # set during shutdown


@dataclass(frozen=True, slots=True)
class LifecycleState:
    phase: LifecyclePhase = LifecyclePhase.CREATED
    stop_reason: str | None = None
    failures: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AppSnapshot:
    session: SessionState
    screen: ScreenState
    audio: AudioState
    intent: IntentState
    agent: AgentState
    execution: ExecutionState
    safety: SafetyState
    lifecycle: LifecycleState

    def as_dict(self) -> dict[str, Any]:
        return {f.name: _plain(getattr(self, f.name)) for f in dataclasses.fields(self)}


def _plain(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, tuple | list):
        return [_plain(v) for v in value]
    return value


class AppState:
    """Container of all state cells for one session. No globals: one per runtime."""

    def __init__(self, session: SessionState, *, mode: OperatingMode) -> None:
        self.session = StateCell("session", session)
        self.screen = StateCell("screen", ScreenState())
        self.audio = StateCell("audio", AudioState())
        self.intent = StateCell("intent", IntentState())
        self.agent = StateCell("agent", AgentState())
        self.execution = StateCell("execution", ExecutionState())
        self.safety = StateCell("safety", SafetyState(mode=mode))
        self.lifecycle = StateCell("lifecycle", LifecycleState())

    def snapshot(self) -> AppSnapshot:
        return AppSnapshot(
            session=self.session.get(),
            screen=self.screen.get(),
            audio=self.audio.get(),
            intent=self.intent.get(),
            agent=self.agent.get(),
            execution=self.execution.get(),
            safety=self.safety.get(),
            lifecycle=self.lifecycle.get(),
        )
