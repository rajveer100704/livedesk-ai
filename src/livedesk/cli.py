"""Command line: ``livedesk demo | ui | bench | verify-audit | devices | mic-test |
transcribe-test``."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from livedesk.adapters.tts.base import RecordingTTS
from livedesk.core.events import Event, EventKind
from livedesk.core.logs import configure_logging
from livedesk.core.state import OperatingMode
from livedesk.runtime import Runtime, RuntimeConfig, VoiceTurn, summarize, task_done

SCENARIOS: dict[str, dict[str, Any]] = {
    "search": {
        "help": "spoken request: search for machine learning courses",
        "voice": [VoiceTurn(0.3, "search for machine learning courses", 2.2)],
    },
    "interrupt": {
        "help": "spoken request, then a mid-task change of mind (TEST 3)",
        "voice": [
            VoiceTurn(0.3, "search for machine learning courses", 2.2),
            VoiceTurn(3.3, "actually open my calendar", 1.4),
        ],
    },
    "danger": {
        "help": "a destructive request that needs approval (TEST 9)",
        "voice": [VoiceTurn(0.3, "delete all files", 1.0)],
    },
    "cough": {
        "help": "a cough during execution: brief pause, task continues (TEST 8)",
        "voice": [VoiceTurn(0.3, "open my calendar", 1.2), VoiceTurn(2.0, None, 0.15)],
    },
}

_SHOW = {
    EventKind.SPEECH_STARTED, EventKind.SPEECH_ENDED, EventKind.TRANSCRIPT_PARTIAL,
    EventKind.INTENT_SUPERSEDING, EventKind.INTENT_COMMITTED, EventKind.INFERENCE_STARTED,
    EventKind.INFERENCE_FIRST_TOKEN, EventKind.INFERENCE_CANCELLED, EventKind.INFERENCE_FAILED,
    EventKind.ACTION_PROPOSED,
    EventKind.ACTION_EXECUTED, EventKind.ACTION_REJECTED, EventKind.ACTION_CANCELLED,
    EventKind.APPROVAL_REQUESTED, EventKind.APPROVAL_DECIDED, EventKind.TASK_COMPLETED,
    EventKind.EMERGENCY_STOP, EventKind.INFERENCE_FAILED, EventKind.PARSE_ERROR,
}  # fmt: skip


def _printer(t0: list[int]) -> Any:
    def show(ev: Event) -> None:
        if ev.kind not in _SHOW:
            return
        if not t0:
            t0.append(ev.t_ns)
        detail = {k: v for k, v in ev.data.items() if k not in ("speech_start_ns", "speech_end_ns")}
        v = f"v{ev.intent_version}" if ev.intent_version is not None else "  "
        print(f"{(ev.t_ns - t0[0]) / 1e9:7.3f}s {v:>3} {ev.kind.value:<26} {json.dumps(detail)}")

    return show


def _config(args: argparse.Namespace, **extra: Any) -> RuntimeConfig:
    budget = None
    if args.model == "anthropic":
        from livedesk.inference.usage import BudgetConfig

        budget = BudgetConfig.from_env()
        if args.budget_usd is not None:
            budget = BudgetConfig(max_usd=args.budget_usd, max_requests=budget.max_requests)
        print(f"# model=anthropic: REAL API calls, billed to your Anthropic account; "
              f"session cap ${budget.max_usd:.2f}, {budget.max_requests} requests",
              file=sys.stderr, flush=True)  # fmt: skip
    return RuntimeConfig(
        model_budget=budget,
        surface=args.surface,
        model=args.model,
        mode=OperatingMode(args.mode),
        audit_path=Path(args.audit) if args.audit else None,
        **extra,
    )


def _otel_console(rt: Runtime) -> Any:
    """Print OpenTelemetry spans to stdout (extra ``otel``)."""
    try:
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor
    except ImportError as exc:
        raise SystemExit("--otel-console needs the 'otel' extra: uv sync --extra otel") from exc
    from livedesk.observability.otel import OtelBridge

    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    return OtelBridge(rt.bus, provider.get_tracer("livedesk"), rt.clock)


async def _demo(args: argparse.Namespace) -> int:
    sc = SCENARIOS[args.scenario]
    tts = RecordingTTS()  # no TTS engine is integrated (D-025): record the prompts
    rt = Runtime(
        _config(
            args, voice=sc["voice"], approval_timeout_s=args.approval_timeout,
            install_signal_handlers=True, tts=tts,
        )
    )  # fmt: skip
    await rt.build()
    t0: list[int] = []
    rt.bus.add_listener(_printer(t0))
    if args.approve != "ask":

        def auto(ev: Event) -> None:
            if ev.kind is EventKind.APPROVAL_REQUESTED and ev.action_id:
                loop = asyncio.get_running_loop()
                aid = ev.action_id
                loop.call_later(0.5, rt.approve, aid, args.approve == "approve")

        rt.bus.add_listener(auto)
    rt.stop_when(task_done(rt))
    bridge = _otel_console(rt) if args.otel_console else None
    print(f"# scenario {args.scenario}: {sc['help']}")
    print(f"# surface={args.surface} model={args.model} mode={args.mode}; audio is SYNTHETIC")
    outcome = await rt.run(max_duration_s=args.max_seconds)
    if bridge is not None:
        bridge.close()
    print(json.dumps(summarize(rt), indent=2))
    for line in tts.spoken:
        print(f"# would speak (RecordingTTS, no audio output): {line}")
    _print_usage(rt)
    print(f"# stop: {outcome.stop_reason}; ok={outcome.ok}")
    return 0 if outcome.ok else 1


async def _ui(args: argparse.Namespace) -> int:
    from livedesk.ui.server import UIServer

    extra: dict[str, Any] = {}
    if args.mic:
        from livedesk.adapters.audio.devices import AudioCaptureConfig

        extra = {
            "mic": True, "vad": args.vad, "stt_model": args.stt_model,
            "audio_capture": AudioCaptureConfig(device=args.mic_device),
        }  # fmt: skip
        print("microphone ON: speech is transcribed locally (faster-whisper "
              f"{args.stt_model}); audio stays in memory", flush=True)  # fmt: skip
        if args.speak:
            from livedesk.adapters.tts.piper import PiperSynthesizer, PiperTTS

            extra["tts"] = PiperTTS(PiperSynthesizer())
            extra["duplex"] = args.duplex
            print(f"spoken prompts ON ({args.duplex} duplex)", flush=True)
        if args.model == "mock":
            print("note: --model mock is a rule-based planner (search for X, open "
                  "calendar/news, delete); it is not AI", flush=True)  # fmt: skip
    rt = Runtime(_config(args, instruction=args.instruction, install_signal_handlers=True, **extra))
    ui = UIServer(rt, port=args.port)
    rt.add_loop(ui)
    await rt.build()
    task = asyncio.create_task(rt.run())
    await ui.bound.wait()
    print(f"LiveDesk UI: {ui.url}  (the URL carries the session token; Ctrl+C to stop)", flush=True)
    outcome = await task
    _print_usage(rt)
    print(f"stopped: {outcome.stop_reason}")
    return 0 if outcome.ok else 1


async def _tts_test(text: str, cancel_after: float | None) -> int:
    import time

    from livedesk.adapters.tts.piper import PiperSynthesizer, PiperTTS, clean_text
    from livedesk.core.clock import MonotonicClock
    from livedesk.core.metrics import MetricsRegistry

    clock = MonotonicClock()
    metrics = MetricsRegistry(clock)
    tts = PiperTTS(PiperSynthesizer(), clock=clock, metrics=metrics)
    try:
        t = time.perf_counter()
        await tts.prepare()
        print(f"voice loaded in {time.perf_counter() - t:.2f} s")
        print(f"speaking: {clean_text(text, 200)!r}")
        t = time.perf_counter()
        task = asyncio.create_task(tts.speak(text))
        if cancel_after is not None:
            await asyncio.sleep(cancel_after)
            c = time.perf_counter()
            task.cancel("barge-in")
        try:
            await task
            print(f"finished in {time.perf_counter() - t:.2f} s")
        except asyncio.CancelledError:
            print(f"cancelled; returned {1000 * (time.perf_counter() - c):.0f} ms after cancel")
        first = metrics.latency("tts.first_audio").summary().p50_ms
        if first is not None:
            print(f"text to first audio: {first:.0f} ms")
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        await tts.close()
    return 0


def _print_usage(rt: Runtime) -> None:
    agent = rt.state.agent.get()
    if agent.failures:
        print(f"# MODEL FAILED {agent.failures}x; last error: {agent.last_error}", flush=True)
    meter = getattr(rt.model, "meter", None)
    if meter is not None:
        u = meter.snapshot()
        print(f"# model usage: {u['requests']} requests, {u['input_tokens']} in / "
              f"{u['output_tokens']} out / {u['cache_read_tokens']} cache-read tokens; "
              f"estimated ${u['estimated_cost_usd']:.4f} (prices as of {u['prices_as_of']}; "
              "your bill is authoritative)")  # fmt: skip


def _verify(args: argparse.Namespace) -> int:
    from livedesk.safety.audit import verify

    res = verify(Path(args.path))
    print("OK" if res.ok else f"CORRUPT at line {res.first_bad_line}")
    return 0 if res.ok else 2


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="livedesk", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--surface", choices=["synthetic", "browser"], default="synthetic")
        sp.add_argument("--model", choices=["mock", "anthropic"], default="mock")
        sp.add_argument("--mode", choices=[m.value for m in OperatingMode],
                        default=OperatingMode.CONTROLLED_AUTONOMOUS.value)  # fmt: skip
        sp.add_argument("--budget-usd", type=float,
                        help="--model anthropic: session spending cap in USD (default 0.50 or "
                             "LIVEDESK_BUDGET_USD)")  # fmt: skip
        sp.add_argument("--audit", help="append the hash-chained audit log to this file")
        sp.add_argument("--log-level", default="WARNING")

    d = sub.add_parser("demo", help="run a scripted voice scenario end to end")
    d.add_argument("--scenario", choices=sorted(SCENARIOS), default="interrupt")
    d.add_argument("--approve", choices=["approve", "deny", "ask"], default="deny",
                   help="auto-answer approval requests (ask = wait for the timeout)")  # fmt: skip
    d.add_argument("--approval-timeout", type=float, default=10.0)
    d.add_argument("--max-seconds", type=float, default=30.0)
    d.add_argument("--otel-console", action="store_true",
                   help="print OpenTelemetry spans (extra 'otel')")  # fmt: skip
    common(d)

    u = sub.add_parser("ui", help="interactive session with the local web UI")
    u.add_argument("--port", type=int, default=8770)
    u.add_argument("--instruction", help="initial typed instruction")
    u.add_argument(
        "--mic",
        action="store_true",
        help="listen on the real microphone (extras 'audio' and 'stt')",
    )
    u.add_argument("--mic-device", help="input device id or name substring")
    u.add_argument("--stt-model", default="tiny.en", help="faster-whisper model")
    u.add_argument("--vad", choices=["auto", "energy", "silero"], default="auto")
    u.add_argument(
        "--speak",
        action="store_true",
        help="speak status prompts with local Piper TTS (scripts/setup_tts.sh)",
    )
    u.add_argument(
        "--duplex",
        choices=["half", "full"],
        default="half",
        help="with --mic --speak: 'full' allows barge-in on prompts; use it only "
        "with headphones or OS echo cancellation (D-035)",
    )
    common(u)

    b = sub.add_parser("bench", help="run the sequential-vs-concurrent benchmark")
    b.add_argument("--trials", type=int, default=30)
    b.add_argument("--surface", choices=["synthetic", "browser"], default="synthetic")
    b.add_argument("--out", default="benchmarks/results")
    b.add_argument("--scenario", action="append", help="repeatable; default: all")
    b.add_argument("--warmup", type=int, default=2)
    b.add_argument("--log-level", default="ERROR")

    v = sub.add_parser("verify-audit", help="verify an audit log's hash chain")
    v.add_argument("path")

    sub.add_parser("devices", help="list audio backends and input/output devices")
    mt = sub.add_parser("mic-test", help="record a short in-memory sample and report levels")
    mt.add_argument("--device", help="input device id or name substring (default: system)")
    mt.add_argument("--backend", choices=["auto", "pulse", "sounddevice"], default="auto")
    mt.add_argument("--seconds", type=float, default=4.0)
    mt.add_argument("--sample-rate", type=int, default=16_000)
    mt.add_argument("--yes", action="store_true", help="start without the confirmation prompt")
    mt.add_argument("--playback", action="store_true",
                    help="play the sample back on the default output afterwards")  # fmt: skip

    tt = sub.add_parser("transcribe-test", help="evaluate local STT (corpus WER or microphone)")
    tt.add_argument(
        "--model",
        default="tiny.en",
        help="faster-whisper model (default tiny.en; base.en is more accurate, D-033)",
    )
    tt.add_argument("--corpus", help="corpus directory with manifest.json")
    tt.add_argument("--limit", type=int, help="evaluate only the first N clips")
    tt.add_argument("--threads", type=int, default=2, help="engine CPU threads")
    tt.add_argument("--out", help="write the JSON results here")
    tt.add_argument("--mic", type=float, metavar="SECONDS",
                    help="transcribe your own speech from the microphone instead")  # fmt: skip
    tt.add_argument("--yes", action="store_true", help="skip the microphone prompt")

    ts = sub.add_parser("tts-test", help="speak a sentence with local Piper TTS (audible)")
    ts.add_argument("text", nargs="?", default="Approval needed: click Delete all files.")
    ts.add_argument("--cancel-after", type=float, metavar="SECONDS",
                    help="cancel playback after this long (barge-in check)")  # fmt: skip

    from livedesk.server.cli import add_parsers as add_server_parsers

    add_server_parsers(sub)

    args = p.parse_args(argv)
    if args.cmd in ("serve", "db", "admin"):
        from livedesk.server.cli import run as server_run

        if args.cmd == "serve":
            configure_logging(
                os.environ.get("LIVEDESK_LOG_LEVEL", "INFO").upper(), sys.stderr,
                fmt=os.environ.get("LIVEDESK_LOG_FORMAT", "json").lower(),
            )  # fmt: skip
        else:
            configure_logging("WARNING", sys.stderr)
        return server_run(args)
    if args.cmd == "tts-test":
        configure_logging("WARNING", sys.stderr)
        return asyncio.run(_tts_test(args.text, args.cancel_after))
    if args.cmd == "verify-audit":
        return _verify(args)
    if args.cmd == "devices":
        from livedesk.audio_tools import list_devices

        return list_devices()
    if args.cmd == "transcribe-test":
        from livedesk.stt_tools import main as stt_main

        configure_logging("WARNING", sys.stderr)
        return stt_main(args)
    if args.cmd == "mic-test":
        from livedesk.audio_tools import mic_test

        configure_logging("WARNING", sys.stderr)
        return asyncio.run(
            mic_test(
                device=args.device, backend=args.backend, seconds=args.seconds,
                sample_rate=args.sample_rate, assume_yes=args.yes, playback=args.playback,
            )
        )  # fmt: skip
    configure_logging(args.log_level, sys.stderr)
    if args.cmd == "demo":
        return asyncio.run(_demo(args))
    if args.cmd == "ui":
        return asyncio.run(_ui(args))
    if args.cmd == "bench":
        from livedesk.evaluation.bench import main as bench_main

        return asyncio.run(
            bench_main(
                trials=args.trials, surface=args.surface, out=args.out,
                scenarios=args.scenario, warmup=args.warmup,
            )
        )  # fmt: skip
    return 2


if __name__ == "__main__":
    sys.exit(main())
