"""Integrated runtime: builds and wires every component for one session (Phase 5).

Four concurrent loops under one :class:`~livedesk.core.coordinator.Coordinator`:

* ``observe``: screen capture and change detection;
* ``listen``: audio, VAD, STT and the versioned intent (only when a voice source is
  configured; typed instructions go straight to the intent manager);
* ``inference``: streamed planning against the latest frame;
* ``execute``: validation, approvals, atomic admission and actuation.

Wiring (each line is a correctness requirement, and each is covered by tests):

* the intent manager's supersede hook cancels in-flight inference (TEST 3);
* a commit of a newer version is seen by inference (cancel) and by the executor
  (purge older proposals);
* e-stop handlers run synchronously: the executor (purge, cancel actuation),
  inference (cancel) and approvals (deny) (TEST 10);
* on shutdown, dispatch is blocked before loops are cancelled;
* the executor pokes the observer after every action and when it needs a fresh view.

Voice input for demos and benchmarks is a :class:`VoiceTurn` timeline. It is
rendered to synthetic audio (speech or noise segments) plus a scripted STT, and it
flows through the **real** VAD → STT → intent path. It is never a real microphone
(``mic=True`` uses :class:`SoundDeviceCapture` if the hardware stack exists).
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from livedesk.adapters.audio.base import Segment, SyntheticAudioSource
from livedesk.adapters.audio.devices import AudioCaptureConfig, AudioDeviceManager
from livedesk.adapters.audio.microphone import MicrophoneSource
from livedesk.adapters.audio.vad import VAD, EnergyVAD
from livedesk.adapters.stt.base import ScriptedSTT, StreamingSTTAdapter
from livedesk.adapters.stt.whisper import FasterWhisperTranscriber, WhisperSTT
from livedesk.adapters.tts.base import StreamingTTSAdapter
from livedesk.core.buffers import LatestFrameBuffer
from livedesk.core.clock import Clock, MonotonicClock
from livedesk.core.coordinator import Coordinator, Loop, RunOutcome
from livedesk.core.echo import DuplexMode, EchoGuard
from livedesk.core.events import EventBus, EventKind
from livedesk.core.intent import IntentManager
from livedesk.core.metrics import MetricsRegistry
from livedesk.core.state import AppState, OperatingMode, SessionState
from livedesk.inference.base import ModelAdapter
from livedesk.inference.mock import DeterministicMockModel, Fault, LatencyProfile
from livedesk.inference.usage import BudgetConfig
from livedesk.pipelines.announce import AnnounceLoop
from livedesk.pipelines.execute import ExecutionConfig, ExecutionLoop
from livedesk.pipelines.infer import InferenceConfig, InferenceLoop
from livedesk.pipelines.listen import ListenLoop
from livedesk.pipelines.observe import Observation, ObserveConfig, ObserveLoop
from livedesk.safety.approvals import ApprovalBroker
from livedesk.safety.audit import AuditLog
from livedesk.safety.controller import SafetyController
from livedesk.safety.risk import PermissionManager

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class VoiceTurn:
    """One scripted utterance: ``text=None`` is a non-speech sound (a cough)."""

    at_s: float  # start, seconds after session start
    text: str | None
    duration_s: float = 1.2


@dataclass(frozen=True)
class RuntimeConfig:
    surface: Literal["synthetic", "browser"] = "synthetic"
    model: Literal["mock", "anthropic"] = "mock"
    model_budget: BudgetConfig | None = None  # real model: spending/request caps (D-036)
    mode: OperatingMode = OperatingMode.CONTROLLED_AUTONOMOUS
    instruction: str | None = None  # typed instruction at start
    voice: Sequence[VoiceTurn] = ()
    # Real microphone input (v0.2): MicrophoneSource → VAD → local Whisper STT.
    mic: bool = False
    audio_capture: AudioCaptureConfig | None = None  # device, rate, bounds
    # "auto": Silero for the microphone when the 'stt' extra is installed, else energy.
    # Synthetic voice always uses energy: Silero (correctly) rejects the synthetic tone.
    vad: Literal["auto", "energy", "silero"] = "auto"
    stt_model: str = "tiny.en"  # faster-whisper model for the microphone path (D-033)
    stt_engine: StreamingSTTAdapter | None = None  # injected STT (tests)
    mock_profile: LatencyProfile = field(default_factory=LatencyProfile)
    mock_faults: Sequence[Fault] = ()
    synthetic_capture_latency_s: float = 0.0
    synthetic_action_latency_s: float = 0.0
    approval_timeout_s: float = 30.0
    audit_path: Path | None = None
    offload: bool = True
    observe: ObserveConfig | None = None
    inference: InferenceConfig | None = None
    execution: ExecutionConfig | None = None
    stt_final_latency_s: float = 0.15
    stt_words_per_second: float = 3.0
    install_signal_handlers: bool = False  # SIGINT/SIGTERM → orderly stop (CLI only)
    # "sequential" swaps the three agent loops for the benchmark baseline (evaluation/)
    architecture: Literal["concurrent", "sequential"] = "concurrent"
    # Spoken status prompts (approval needed, done, e-stop). None = no announce loop,
    # which is what the benchmark uses.
    tts: StreamingTTSAdapter | None = None
    # Microphone + spoken prompts: how the agent's own voice is handled (D-035).
    # "half": speech starting over a prompt is ignored (safe with speakers).
    # "full": barge-in on prompts; needs headphones or OS echo cancellation.
    duplex: DuplexMode = "half"
    mock_seed: int = 11


def make_vad(kind: str, *, microphone: bool) -> VAD:
    """Choose the VAD (D-034). ``auto`` = Silero for real audio when available."""
    if kind == "energy" or (kind == "auto" and not microphone):
        return EnergyVAD()
    try:
        from livedesk.adapters.audio.silero import SileroVAD

        return SileroVAD()
    except (ImportError, RuntimeError) as exc:
        if kind == "silero":
            raise
        log.warning("Silero VAD unavailable (%s); using the energy VAD", exc)
        return EnergyVAD()


def voice_script(turns: Sequence[VoiceTurn], tail_s: float = 1.0) -> list[Segment]:
    segments: list[Segment] = []
    t = 0.0
    for turn in sorted(turns, key=lambda v: v.at_s):
        if turn.at_s > t:
            segments.append(Segment("silence", turn.at_s - t))
            t = turn.at_s
        kind: Literal["speech", "noise"] = "speech" if turn.text is not None else "noise"
        segments.append(Segment(kind, turn.duration_s, 0.3 if kind == "speech" else 0.5))
        t += turn.duration_s
    segments.append(Segment("silence", tail_s))
    return segments


class Runtime:
    def __init__(
        self,
        config: RuntimeConfig,
        *,
        clock: Clock | None = None,
        model: ModelAdapter | None = None,
        audio_manager: AudioDeviceManager | None = None,
        surface: Any | None = None,
    ) -> None:
        """``surface``: an already-started surface to drive (e.g. a browser session from
        BrowserSessionManager). The runtime still closes it at shutdown."""
        self.cfg = config
        self._surface_override = surface
        self._audio_manager = audio_manager
        self.clock = clock or MonotonicClock()
        self.session_id = uuid.uuid4().hex[:12]
        self.bus = EventBus(self.clock, session_id=self.session_id)
        self.metrics = MetricsRegistry(self.clock)
        self.state = AppState(SessionState(self.session_id, time.time_ns()), mode=config.mode)
        self.intent = IntentManager(self.state.intent.claim_writer("intent"), self.clock, self.bus)
        self.safety = SafetyController(self.state.safety.claim_writer("safety"), self.bus)
        self.approvals = ApprovalBroker(self.clock, self.bus, timeout_s=config.approval_timeout_s)
        self.audit = AuditLog(self.clock, config.audit_path, session_id=self.session_id)
        self.buffer: LatestFrameBuffer[Observation] = LatestFrameBuffer(self.metrics)
        self.surface: Any = None
        self._model_override = model
        self.model: ModelAdapter | None = None
        self.coordinator: Coordinator | None = None
        self.observe: ObserveLoop | None = None
        self.inference: InferenceLoop | None = None
        self.execute: ExecutionLoop | None = None
        self.listen: ListenLoop | None = None
        self.microphone: MicrophoneSource | None = None
        self.vad: VAD | None = None
        self.echo: EchoGuard | None = None
        self.perms = PermissionManager()
        self._stop_when: Callable[[], str | None] | None = None
        self._extra_loops: list[Loop] = []

    # -- construction ------------------------------------------------------------------

    async def _make_surface(self) -> Any:
        if self._surface_override is not None:
            if self.cfg.surface == "browser":
                from livedesk.adapters.browser import ORIGIN

                self.perms = PermissionManager((ORIGIN,))
            return self._surface_override
        if self.cfg.surface == "browser":
            from livedesk.adapters.browser import ORIGIN, PlaywrightSurface

            surface = PlaywrightSurface()
            await surface.start()
            self.perms = PermissionManager((ORIGIN,))
            return surface
        from livedesk.sandbox import site

        return site.make_surface(
            self.clock,
            capture_latency_s=self.cfg.synthetic_capture_latency_s,
            action_latency_s=self.cfg.synthetic_action_latency_s,
        )

    def _make_model(self) -> ModelAdapter:
        if self._model_override is not None:
            return self._model_override
        if self.cfg.model == "anthropic":
            from livedesk.inference.anthropic_adapter import AnthropicModel

            return AnthropicModel(budget=self.cfg.model_budget)
        return DeterministicMockModel(
            self.clock,
            profile=self.cfg.mock_profile,
            faults=self.cfg.mock_faults,
            seed=self.cfg.mock_seed,
        )

    async def build(self) -> None:
        cfg = self.cfg
        self.surface = await self._make_surface()
        prepare = getattr(self.cfg.tts, "prepare", None)
        if prepare is not None:
            await prepare()  # load the voice now, not on the first prompt
        self.model = self._make_model()
        if cfg.architecture == "sequential":
            self._build_sequential()
            return
        st = self.state
        obs_cfg = cfg.observe or ObserveConfig(offload=cfg.offload)
        self.observe = ObserveLoop(
            self.clock, self.surface, self.buffer, st.screen.claim_writer("observe"),
            self.bus, self.metrics, obs_cfg,
        )  # fmt: skip
        self.execute = ExecutionLoop(
            self.clock, self.surface, self.buffer, st.execution.claim_writer("execute"),
            st.intent, st.safety, self.bus, self.metrics, self.approvals, self.audit,
            perms=self.perms,
            on_actuated=lambda: self._poke(expect_change=True),
            request_view=lambda: self._poke(),
            config=cfg.execution,
        )  # fmt: skip
        self.inference = InferenceLoop(
            self.clock, self.model, self.buffer, self.execute,
            st.agent.claim_writer("inference"), st.intent, st.screen, st.safety,
            self.bus, self.metrics, viewport=self.surface.viewport,
            config=cfg.inference or InferenceConfig(offload=cfg.offload),
        )  # fmt: skip
        loops: list[Loop] = [self.observe, self.inference, self.execute]
        if cfg.voice or cfg.mic:
            loops.append(self._make_listen())
        loops.append(_Watch(self))
        if cfg.tts is not None:
            loops.append(AnnounceLoop(cfg.tts, self.bus))
        loops.extend(self._extra_loops)
        # -- wiring ----------------------------------------------------------------
        inference, execute = self.inference, self.execute

        def cancel_inference(reason: str) -> None:
            inference.cancel_inflight(reason)

        def deny_approvals(reason: str) -> None:
            self.approvals.cancel_all(reason)

        self.intent.on_supersede(lambda _st, reason: cancel_inference(reason))
        self.safety.on_emergency_stop("execute", execute.emergency_stop)
        self.safety.on_emergency_stop("inference", cancel_inference)
        self.safety.on_emergency_stop("approvals", deny_approvals)
        self.safety.on_emergency_stop("audit", lambda r: self._audit_estop(r))
        self.coordinator = Coordinator(
            self.clock, self.bus, st.lifecycle.claim_writer("coordinator"), loops,
            loop_cancel_timeout_s=3.0, install_signal_handlers=cfg.install_signal_handlers,
        )  # fmt: skip
        self.coordinator.before_cancel("block-dispatch", self.safety.block_dispatch)
        self.coordinator.after_cancel("close-surface", self._close_surface)

    def _build_sequential(self) -> None:
        from livedesk.evaluation.baseline import SequentialAgent

        assert self.model is not None
        agent = SequentialAgent(
            self.clock, self.surface, self.model, self.state.intent, self.bus, self.metrics,
            self.approvals, self.audit, perms=self.perms,
        )  # fmt: skip
        loops: list[Loop] = [agent]
        if self.cfg.voice or self.cfg.mic:
            loops.append(self._make_listen())
        loops.append(_Watch(self))
        if self.cfg.tts is not None:
            loops.append(AnnounceLoop(self.cfg.tts, self.bus))
        loops.extend(self._extra_loops)

        def deny_approvals(reason: str) -> None:
            self.approvals.cancel_all(reason)

        # The baseline has no cancellable stages: an emergency stop ends the session.
        self.safety.on_emergency_stop("approvals", deny_approvals)
        self.safety.on_emergency_stop("audit", lambda r: self._audit_estop(r))
        self.safety.on_emergency_stop("stop", lambda r: self.stop(f"emergency stop: {r}"))
        self.coordinator = Coordinator(
            self.clock, self.bus, self.state.lifecycle.claim_writer("coordinator"), loops,
            loop_cancel_timeout_s=3.0, install_signal_handlers=self.cfg.install_signal_handlers,
        )  # fmt: skip
        self.coordinator.after_cancel("close-surface", self._close_surface)

    def _make_listen(self) -> ListenLoop:
        cfg = self.cfg
        audio_writer = self.state.audio.claim_writer("listen")
        stt: StreamingSTTAdapter
        if cfg.mic:
            audio: Any = MicrophoneSource(
                self.clock, cfg.audio_capture, manager=self._audio_manager,
                on_overflow=lambda c: self.listen.report_overflow(c.seq) if self.listen else None,
            )  # fmt: skip
            self.microphone = audio
            stt = cfg.stt_engine or WhisperSTT(
                self.clock, FasterWhisperTranscriber(cfg.stt_model), metrics=self.metrics
            )
        else:
            audio = SyntheticAudioSource(self.clock, voice_script(cfg.voice))
            utterances = [t.text for t in sorted(cfg.voice, key=lambda v: v.at_s)]
            stt = cfg.stt_engine or ScriptedSTT(
                self.clock, utterances, words_per_second=cfg.stt_words_per_second,
                final_latency_s=cfg.stt_final_latency_s,
            )  # fmt: skip
        self.vad = make_vad(cfg.vad, microphone=cfg.mic)
        if cfg.mic and cfg.tts is not None:
            self.echo = EchoGuard(self.clock, self.bus, mode=cfg.duplex)
        self.listen = ListenLoop(
            audio, self.vad, stt, self.intent, audio_writer, self.bus, self.metrics,
            echo=self.echo,
        )  # fmt: skip
        return self.listen

    def _poke(self, *, expect_change: bool = False) -> None:
        if self.observe is not None:
            self.observe.poke(expect_change=expect_change)

    def _audit_estop(self, reason: str) -> None:
        self.audit.append("emergency_stop", reason=reason)

    async def _close_surface(self) -> None:
        if self.surface is not None:
            await self.surface.close()
        close_tts = getattr(self.cfg.tts, "close", None)
        if close_tts is not None:
            with contextlib.suppress(Exception):
                await close_tts()
        if self.echo is not None:
            self.echo.close()
        meter = getattr(self.model, "meter", None)
        if meter is not None:  # real model: tokens and estimated cost, kept with the audit (D-036)
            self.audit.append("model_usage", **meter.snapshot())
        self.audit.close()

    def add_loop(self, loop: Loop) -> None:
        """Run an extra loop (e.g. the UI server) under the coordinator. Before build()."""
        if self.coordinator is not None:
            raise RuntimeError("add_loop() must be called before build()")
        self._extra_loops.append(loop)

    # -- control surface (UI / CLI) ----------------------------------------------------

    def instruct(self, text: str) -> None:
        self.intent.set_instruction(text)

    def approve(self, action_id: str, approved: bool) -> bool:
        return self.approvals.decide(action_id, approved)

    def emergency_stop(self, reason: str = "user") -> None:
        self.safety.emergency_stop(reason)

    def reset_emergency_stop(self) -> None:
        self.safety.reset()

    def set_mode(self, mode: OperatingMode) -> None:
        self.safety.set_mode(mode)

    def stop(self, reason: str = "user") -> None:
        if self.coordinator is not None:
            self.coordinator.request_stop(reason)

    def stop_when(self, predicate: Callable[[], str | None]) -> None:
        """``predicate()`` returns a stop reason, or None to keep running."""
        self._stop_when = predicate

    def snapshot(self) -> dict[str, Any]:
        snap = self.state.snapshot().as_dict()
        snap["approvals"] = self.approvals.describe_pending()
        snap["metrics"] = self.metrics.snapshot()
        return snap

    # -- run -----------------------------------------------------------------------------

    async def run(self, *, max_duration_s: float | None = None) -> RunOutcome:
        if self.coordinator is None:
            await self.build()
        assert self.coordinator is not None
        self._deadline = (
            None if max_duration_s is None else self.clock.now_ns() + int(max_duration_s * 1e9)
        )
        self.audit.append(
            "session_started",
            surface=self.cfg.surface,
            model=getattr(self.model, "name", "?"),
            mode=self.cfg.mode.value,
            pid=os.getpid(),
        )
        if self.cfg.instruction:
            self.instruct(self.cfg.instruction)
        return await self.coordinator.run()


class _Watch:
    """Stops the session on a deadline or a caller-supplied condition."""

    name = "watch"

    def __init__(self, rt: Runtime) -> None:
        self._rt = rt

    async def run(self) -> None:
        rt = self._rt
        while True:
            await rt.clock.sleep(0.02)
            deadline = getattr(rt, "_deadline", None)
            if deadline is not None and rt.clock.now_ns() >= deadline:
                rt.stop("max duration reached")
                return
            if rt._stop_when is not None and (reason := rt._stop_when()) is not None:
                rt.stop(reason)
                return


def task_done(rt: Runtime) -> Callable[[], str | None]:
    """Stop condition: the current intent's task completed and nothing is outstanding."""

    def check() -> str | None:
        st = rt.state.snapshot()
        v = st.intent.committed_version
        if (
            st.agent.task_done_version == v
            and v > 0
            and rt.execute is not None
            and rt.execute.outstanding(v) == 0
        ):
            return "task completed"
        if st.intent.is_stop:
            return "user said stop"
        return None

    return check


async def run_once(config: RuntimeConfig, *, max_duration_s: float = 30.0) -> Runtime:
    """Convenience: run until the task completes (or the deadline), return the runtime."""
    rt = Runtime(config)
    await rt.build()
    rt.stop_when(task_done(rt))
    await rt.run(max_duration_s=max_duration_s)
    return rt


def summarize(rt: Runtime) -> dict[str, Any]:
    ev = rt.bus.events
    return {
        "session": rt.session_id,
        "intent_version": rt.state.intent.get().committed_version,
        "instruction": rt.state.intent.get().committed_text,
        "url": rt.surface.identity().locator if rt.surface is not None else None,
        "executed": [e.data.get("action") for e in ev(EventKind.ACTION_EXECUTED)],
        "rejected": [
            (e.data.get("action"), e.data.get("reason")) for e in ev(EventKind.ACTION_REJECTED)
        ],
        "model_calls": len(list(ev(EventKind.INFERENCE_STARTED))),
        "inference_cancelled": len(list(ev(EventKind.INFERENCE_CANCELLED))),
        "inference_failed": len(list(ev(EventKind.INFERENCE_FAILED))),
        "last_model_error": rt.state.agent.get().last_error,
        "suppressed": rt.state.agent.get().suppressed,
    }  # fmt: skip
