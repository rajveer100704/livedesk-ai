"""Hardware audio diagnostics: ``livedesk devices`` and ``livedesk mic-test``.

The microphone is opened only after an explicit user action: answering the prompt,
or passing ``--yes``. The test sample is kept **in memory only** and discarded when
the command exits. Nothing is written to disk, so there is no file to clean up.
"""

from __future__ import annotations

import asyncio
import math
import sys
from dataclasses import dataclass
from typing import TextIO

import numpy as np
from numpy.typing import NDArray

from livedesk.adapters.audio.base import AudioChunk, AudioDeviceUnavailableError
from livedesk.adapters.audio.devices import AudioCaptureConfig, AudioDeviceManager
from livedesk.adapters.audio.microphone import CLIP_LEVEL, MicrophoneSource
from livedesk.adapters.audio.vad import EnergyVAD, VadEventKind
from livedesk.core.clock import MonotonicClock

SILENCE_DBFS = -50.0  # below this RMS the input is effectively silent (muted or no mic)
CLIP_FRACTION = 0.001  # more than 0.1 % of samples at full scale = clipping


def dbfs(x: float) -> float:
    return 20 * math.log10(x) if x > 0 else -math.inf


@dataclass(frozen=True, slots=True)
class MicReport:
    seconds: float
    sample_rate: int
    channels: int
    rms_dbfs: float
    peak: float
    peak_dbfs: float
    clipped_fraction: float
    silent: bool
    clipping: bool
    speech_segments: tuple[tuple[float, float], ...]  # (start_s, end_s) by EnergyVAD

    def verdict(self) -> str:
        if self.silent:
            return "SILENT: no usable signal (muted, wrong device, or microphone permission denied)"
        if self.clipping:
            return "CLIPPING: input too loud, lower the microphone gain"
        if not self.speech_segments:
            return "SIGNAL BUT NO SPEECH DETECTED: speak during the test or raise the gain"
        return "OK: speech detected"


def analyze(chunks: list[AudioChunk], sample_rate: int) -> MicReport:
    samples: NDArray[np.float32] = (
        np.concatenate([c.samples for c in chunks]) if chunks else np.zeros(0, np.float32)
    )
    n = len(samples)
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64)))) if n else 0.0
    peak = float(np.max(np.abs(samples))) if n else 0.0
    clipped = float(np.count_nonzero(np.abs(samples) >= CLIP_LEVEL) / n) if n else 0.0
    vad = EnergyVAD()
    segs: list[tuple[float, float]] = []
    start: float | None = None
    t0 = chunks[0].t_start_ns if chunks else 0
    for c in chunks:
        for ev in vad.process(c):
            t = (ev.t_ns - t0) / 1e9
            if ev.kind is VadEventKind.START:
                start = t
            elif start is not None:
                segs.append((round(start, 3), round(t, 3)))
                start = None
    if start is not None:
        segs.append((round(start, 3), round(n / sample_rate, 3)))
    return MicReport(
        seconds=n / sample_rate,
        sample_rate=sample_rate,
        channels=1,
        rms_dbfs=round(dbfs(rms), 1),
        peak=round(peak, 4),
        peak_dbfs=round(dbfs(peak), 1),
        clipped_fraction=clipped,
        silent=dbfs(rms) < SILENCE_DBFS,
        clipping=clipped > CLIP_FRACTION,
        speech_segments=tuple(segs),
    )


def list_devices(manager: AudioDeviceManager | None = None, out: TextIO = sys.stdout) -> int:
    manager = manager or AudioDeviceManager()
    for name, ok, why in manager.status():
        print(f"backend {name:<12} {'usable' if ok else 'unavailable'}: {why}", file=out)
    try:
        devices = manager.list_devices()
    except AudioDeviceUnavailableError as exc:
        print(f"error: {exc}", file=out)
        return 2
    print(f"{'':2}{'kind':<8}{'id':<34}{'rate':>7}  name", file=out)
    for d in devices:
        kind = "input" if d.is_input else "output"
        if d.is_monitor:
            kind = "monitor"
        default = "*" if (d.is_default_input or d.is_default_output) else " "
        rate = d.default_sample_rate or "-"
        print(f"{default} {kind:<8}{d.device_id[:33]:<34}{rate!s:>7}  {d.name}", file=out)
    print("(* = default; 'monitor' sources record speaker output, not a microphone)", file=out)
    return 0


def _meter(level: float, width: int = 40) -> str:
    db = max(-60.0, dbfs(level))
    filled = round((db + 60) / 60 * width)
    return "#" * filled + "." * (width - filled) + f" {db:6.1f} dBFS"


async def record(
    config: AudioCaptureConfig, seconds: float, *, out: TextIO = sys.stderr
) -> tuple[list[AudioChunk], dict[str, object], str]:
    src = MicrophoneSource(MonotonicClock(), config)
    await src.start()
    device = src.device.name if src.device else "?"
    chunks: list[AudioChunk] = []
    need = round(seconds * config.sample_rate)
    got = 0
    try:
        while got < need:
            chunk = await asyncio.wait_for(src.read(), timeout=config.stall_timeout_s + 3)
            if chunk is None:
                break
            chunks.append(chunk)
            got += len(chunk.samples)
            if len(chunks) % 5 == 0:
                print(f"\r  {_meter(chunk.rms())}", end="", file=out, flush=True)
        print(file=out)
    finally:
        await src.close()
    return chunks, src.metrics.as_dict(), device


async def mic_test(
    *,
    device: str | None,
    backend: str,
    seconds: float,
    sample_rate: int,
    assume_yes: bool,
    playback: bool,
    out: TextIO = sys.stdout,
) -> int:
    code = list_devices(AudioDeviceManager(), out)
    if code:
        return code
    if not assume_yes:
        if not sys.stdin.isatty():
            print("refusing to open the microphone without confirmation (use --yes)", file=out)
            return 2
        answer = await asyncio.to_thread(
            input, f"\nPress Enter to record {seconds:.0f} s from the microphone (q to quit): "
        )
        if answer.strip().lower().startswith("q"):
            return 0
    cfg = AudioCaptureConfig(backend=backend, device=device, sample_rate=sample_rate)  # type: ignore[arg-type]
    print(f"recording {seconds:.1f} s; speak now (kept in memory only) ...", file=out)
    try:
        chunks, metrics, dev = await record(cfg, seconds)
    except (AudioDeviceUnavailableError, TimeoutError) as exc:
        print(f"microphone error: {exc}", file=out)
        return 2
    rep = analyze(chunks, sample_rate)
    print(f"device: {dev}  backend: {metrics['backend']}", file=out)
    print(f"format: {rep.sample_rate} Hz, {rep.channels} channel, float32 (from s16)", file=out)
    print(f"captured: {rep.seconds:.2f} s   blocks: {metrics['blocks']}   "
          f"overflows: {metrics['overflows']}   errors: {metrics['errors']}", file=out)  # fmt: skip
    print(f"level: RMS {rep.rms_dbfs} dBFS, peak {rep.peak} ({rep.peak_dbfs} dBFS), "
          f"clipped {rep.clipped_fraction:.4%}", file=out)  # fmt: skip
    print(f"speech segments (EnergyVAD): {list(rep.speech_segments) or 'none'}", file=out)
    print(f"result: {rep.verdict()}", file=out)
    if playback and chunks:
        from livedesk.adapters.audio.output import play_samples

        print("playing the recording back on the default output ...", file=out)
        await play_samples(np.concatenate([c.samples for c in chunks]), sample_rate,
                           backend=backend)  # fmt: skip
    del chunks  # the sample is discarded here; it was never written to disk
    return 0 if not (rep.silent or rep.clipping) else 1
