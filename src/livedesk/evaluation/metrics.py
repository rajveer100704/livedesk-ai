"""Per-trial metrics, computed identically for both architectures from the event log.

Every latency names its start and end events (``DEFINITIONS``). All timestamps come
from the same monotonic clock as the bus events.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from livedesk.core.events import Event, EventKind

ACTUATING_KINDS = frozenset({"click", "type_text", "press_key", "scroll", "navigate"})
STALE_REASONS = frozenset(
    {
        "STALE_FRAME", "STALE_INTENT", "SURFACE_CHANGED", "TARGET_CHANGED",
        "TARGET_NOT_FOUND", "TARGET_OCCLUDED", "TARGET_DISABLED", "VIEW_MOVED",
    }
)  # fmt: skip

# Pricing used for the *illustrative* cost estimate (Claude Opus 5.5, USD per MTok).
PRICE_IN_PER_MTOK = 4.0
PRICE_OUT_PER_MTOK = 20.0

DEFINITIONS: dict[str, str] = {
    "speech_end_to_first_action_ms": (
        "start: speech.ended.data.speech_end_ns of the utterance that produced the task's "
        "intent version (the end of the last voiced 20 ms audio chunk, as the VAD reports "
        "it; it does not include the VAD's end-of-speech hangover). end: t_ns of the first "
        "action.executed of that version whose action is actuating (not wait/done), "
        "published after the surface reports the action complete"
    ),
    "frame_to_first_action_ms": (
        "start: source_captured_at_ns of that first executed action (when its screenshot "
        "finished capturing). end: as above"
    ),
    "task_completion_ms": (
        "start: speech_end_ns of the last utterance. end: t_ns of task.completed for "
        "the final intent version"
    ),
    "ttft_ms": "first inference request of the final version: inference.first_token.ttft_ms",
    "model_completion_ms": (
        "first inference request of the final version: inference.started.t_ns → "
        "inference.completed.t_ns (same request_id)"
    ),
    "validation_ms": (
        "every actuating action: the action.validation stage (validation start → verdict)"
    ),
    "execution_ms": "every actuating action: the action.execution stage (dispatch → done)",
    "interruption_recovery_ms": (
        "interruption scenario only: speech_end_ns of the correcting utterance → the first "
        "actuating action.executed of the new version"
    ),
    "obsolete_actions_after_correction": (
        "interruption scenario only: actuating actions of an older version executed after "
        "speech.started.data.speech_start_ns of the correcting utterance"
    ),
    "frames": (
        "received: frames captured (observe.frames.received); consumed: distinct frames "
        "sent to the model (inference.started.frame_id); dropped: received − consumed "
        "(superseded by a newer frame before any request used them)"
    ),
    "incorrect_actions": (
        "executed clicks whose element actually hit (surface record, synthetic surface "
        "only) differs from the element the plan targeted (topmost element at the point "
        "in the source screenshot), plus obsolete actions after a correction"
    ),
}


@dataclass
class TrialMetrics:
    scenario: str
    architecture: str
    pair: int
    seed: int
    success: bool
    failure: str | None
    stop_reason: str | None
    wall_s: float
    speech_end_to_first_action_ms: float | None
    frame_to_first_action_ms: float | None
    task_completion_ms: float | None
    ttft_ms: float | None
    model_completion_ms: float | None
    validation_ms: list[float]
    execution_ms: list[float]
    interruption_recovery_ms: float | None
    obsolete_actions_after_correction: int | None
    actions_executed: int
    incorrect_actions: int | None
    proposals: int
    rejections: dict[str, int]
    stale_rejections: int
    model_requests: int
    inference_cancelled: int
    input_tokens: int
    output_tokens: int
    est_cost_usd: float
    frames_received: int
    frames_consumed: int
    frames_dropped: int
    extra: dict[str, Any] = field(default_factory=dict)


def _num(v: object) -> float:
    if isinstance(v, int | float):
        return float(v)
    raise TypeError(f"expected a number, got {v!r}")


def _ms(a: int, b: int) -> float:
    return (b - a) / 1e6


def _first_actuating(events: Sequence[Event], version: int) -> Event | None:
    for e in events:
        if (
            e.kind is EventKind.ACTION_EXECUTED
            and e.intent_version == version
            and e.data.get("action_kind") in ACTUATING_KINDS
        ):
            return e
    return None


def compute(
    *,
    scenario: str,
    architecture: str,
    pair: int,
    seed: int,
    events: Sequence[Event],
    expected_versions: int,
    interruption: bool,
    title_ok: bool,
    stop_reason: str | None,
    wall_s: float,
    counters: dict[str, int],
    validation_ns: Sequence[int],
    execution_ns: Sequence[int],
    click_hits: Sequence[str | None] | None,
) -> TrialMetrics:
    def by(k: EventKind) -> list[Event]:
        return [e for e in events if e.kind is k]

    ended = by(EventKind.SPEECH_ENDED)
    started = by(EventKind.SPEECH_STARTED)
    commits = by(EventKind.INTENT_COMMITTED)
    executed = by(EventKind.ACTION_EXECUTED)
    final_v = max((e.intent_version or 0 for e in commits), default=0)
    first_v = min((e.intent_version or 0 for e in commits), default=0)

    def speech_end_for(version: int) -> int | None:
        # the utterance that produced `version`: the last speech end before its commit
        c = next((e for e in commits if e.intent_version == version), None)
        if c is None:
            return None
        prior = [e for e in ended if e.seq < c.seq]
        return int(_num(prior[-1].data["speech_end_ns"])) if prior else None

    # first action latency: the first task's intent version
    fa = _first_actuating(events, first_v) if first_v else None
    s_end = speech_end_for(first_v) if first_v else None
    speech_to_first = _ms(s_end, fa.t_ns) if fa and s_end is not None else None
    cap_ns = fa.data.get("source_captured_at_ns") if fa else None
    frame_to_first = _ms(cap_ns, fa.t_ns) if fa and isinstance(cap_ns, int) else None

    done = next((e for e in by(EventKind.TASK_COMPLETED) if e.intent_version == final_v), None)
    last_end = int(_num(ended[-1].data["speech_end_ns"])) if ended else None
    completion = _ms(last_end, done.t_ns) if done and last_end is not None else None

    starts = [e for e in by(EventKind.INFERENCE_STARTED) if e.intent_version == final_v]
    ttft = completion_ms = None
    if starts:
        rid = starts[0].request_id
        ft = next((e for e in by(EventKind.INFERENCE_FIRST_TOKEN) if e.request_id == rid), None)
        cp = next((e for e in by(EventKind.INFERENCE_COMPLETED) if e.request_id == rid), None)
        ttft = _num(ft.data["ttft_ms"]) if ft else None
        completion_ms = _ms(starts[0].t_ns, cp.t_ns) if cp else None

    recovery = obsolete = None
    if interruption:
        fv = _first_actuating(events, final_v)
        v_end = speech_end_for(final_v)
        recovery = _ms(v_end, fv.t_ns) if fv and v_end is not None else None
        correction_start = (
            int(_num(started[-1].data["speech_start_ns"])) if len(started) >= 2 else None
        )
        obsolete = sum(
            1
            for e in executed
            if correction_start is not None
            and (e.intent_version or 0) < final_v
            and e.data.get("action_kind") in ACTUATING_KINDS
            and e.t_ns > correction_start
        )

    act = [e for e in executed if e.data.get("action_kind") in ACTUATING_KINDS]
    incorrect: int | None = None
    if click_hits is not None:
        planned = [
            e.data.get("expected_label") for e in act if e.data.get("action_kind") == "click"
        ]
        wrong = sum(1 for p, h in zip(planned, click_hits, strict=False) if p != h)
        incorrect = wrong + (obsolete or 0)

    rejections = Counter(str(e.data.get("reason")) for e in by(EventKind.ACTION_REJECTED))
    completed = by(EventKind.INFERENCE_COMPLETED)
    tin = sum(int(_num(e.data.get("input_tokens") or 0)) for e in completed)
    tout = sum(int(_num(e.data.get("output_tokens") or 0)) for e in completed)

    received = counters.get("observe.frames.received", 0)
    used = {e.frame_id for e in by(EventKind.INFERENCE_STARTED) if e.frame_id is not None}

    failure = None
    if final_v != expected_versions:
        failure = f"expected {expected_versions} intent version(s), saw {final_v}"
    elif done is None:
        failure = "task not completed before the deadline"
    elif not title_ok:
        failure = "final page is not the expected one"
    return TrialMetrics(
        scenario=scenario,
        architecture=architecture,
        pair=pair,
        seed=seed,
        success=failure is None,
        failure=failure,
        stop_reason=stop_reason,
        wall_s=round(wall_s, 3),
        speech_end_to_first_action_ms=speech_to_first,
        frame_to_first_action_ms=frame_to_first,
        task_completion_ms=completion,
        ttft_ms=ttft,
        model_completion_ms=completion_ms,
        validation_ms=[v / 1e6 for v in validation_ns],
        execution_ms=[v / 1e6 for v in execution_ns],
        interruption_recovery_ms=recovery,
        obsolete_actions_after_correction=obsolete,
        actions_executed=len(act),
        incorrect_actions=incorrect,
        proposals=len(by(EventKind.ACTION_PROPOSED)),
        rejections=dict(rejections),
        stale_rejections=sum(n for r, n in rejections.items() if r in STALE_REASONS),
        model_requests=len(by(EventKind.INFERENCE_STARTED)),
        inference_cancelled=len(by(EventKind.INFERENCE_CANCELLED)),
        input_tokens=tin,
        output_tokens=tout,
        est_cost_usd=(tin * PRICE_IN_PER_MTOK + tout * PRICE_OUT_PER_MTOK) / 1e6,
        frames_received=received,
        frames_consumed=len(used),
        frames_dropped=received - len(used),
    )
