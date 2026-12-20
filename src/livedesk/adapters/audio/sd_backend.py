"""PortAudio backend via ``sounddevice`` (optional extra ``audio``, MIT licence).

This is the backend for macOS and Windows, where the ``sounddevice`` wheels bundle
PortAudio, and for Linux systems with ``libportaudio2`` installed.

If the device rejects the requested sample rate, the stream captures at the device's
default rate and resamples to the requested rate before delivery, so callers always
receive the rate they asked for.
"""

from __future__ import annotations

import threading
from typing import Any

import numpy as np
from numpy.typing import NDArray

from livedesk.adapters.audio.base import AudioDeviceUnavailableError
from livedesk.adapters.audio.devices import (
    AudioDeviceInfo,
    BlockCallback,
    ErrorCallback,
    resample_linear,
)


def _sd() -> Any:
    try:
        import sounddevice as sd  # type: ignore[import-untyped,import-not-found,unused-ignore]
    except (ImportError, OSError) as exc:
        raise AudioDeviceUnavailableError(
            f"sounddevice/PortAudio unavailable ({exc}); install the 'audio' extra and, "
            "on Linux, libportaudio2"
        ) from exc
    return sd


class _SdInput:
    def __init__(
        self,
        sd: Any,
        device: int,
        target_rate: int,
        block_samples: int,
        on_block: BlockCallback,
        on_error: ErrorCallback,
    ) -> None:
        self._target = target_rate
        self._on_block = on_block
        self._on_error = on_error
        rate = target_rate
        try:
            sd.check_input_settings(device=device, channels=1, dtype="float32", samplerate=rate)
        except Exception:
            rate = int(sd.query_devices(device)["default_samplerate"])
        self._rate = rate
        blocksize = max(1, round(block_samples * rate / target_rate))
        try:
            self._stream = sd.InputStream(
                device=device,
                samplerate=rate,
                blocksize=blocksize,
                channels=1,
                dtype="float32",
                callback=self._callback,
                finished_callback=self._finished,
            )
        except Exception as exc:
            raise AudioDeviceUnavailableError(f"cannot open input device: {exc}") from exc
        self._stopping = False

    def _callback(
        self, indata: NDArray[np.float32], frames: int, time: object, status: Any
    ) -> None:
        block = np.asarray(indata[:, 0], dtype=np.float32)
        if self._rate != self._target:
            block = resample_linear(block, self._rate, self._target)
        self._on_block(block.copy())

    def _finished(self) -> None:  # PortAudio stopped the stream (device loss, or our stop)
        if not self._stopping:
            self._on_error(AudioDeviceUnavailableError("input stream stopped by the device"))

    def start(self) -> None:
        self._stream.start()

    def stop(self) -> None:
        self._stopping = True
        self._stream.stop()

    def close(self) -> None:
        self._stopping = True
        self._stream.close()


class _SdOutput:
    PIECE_MS = 40

    def __init__(self, sd: Any, device: int, rate: int) -> None:
        self._rate = rate
        self._cancel = threading.Event()
        try:
            self._stream = sd.OutputStream(device=device, samplerate=rate, channels=1,
                                           dtype="float32", latency="low")  # fmt: skip
            self._stream.start()
        except Exception as exc:
            raise AudioDeviceUnavailableError(f"cannot open output device: {exc}") from exc

    def write(self, samples: NDArray[np.float32]) -> None:
        self._cancel.clear()
        piece = max(1, self._rate * self.PIECE_MS // 1000)
        for i in range(0, len(samples), piece):
            if self._cancel.is_set():
                self._stream.abort()  # drop what is queued
                self._stream.start()
                return
            self._stream.write(np.ascontiguousarray(samples[i : i + piece], dtype=np.float32))

    def flush(self) -> None:
        self._cancel.set()

    def close(self) -> None:
        self._cancel.set()
        self._stream.close()


class SoundDeviceBackend:
    name = "sounddevice"

    def available(self) -> tuple[bool, str]:
        try:
            _sd()
        except AudioDeviceUnavailableError as exc:
            return False, str(exc)
        return True, "ok"

    def list_devices(self) -> list[AudioDeviceInfo]:
        sd = _sd()
        try:
            devices = sd.query_devices()
            default_in, default_out = sd.default.device
        except Exception as exc:
            raise AudioDeviceUnavailableError(f"cannot query PortAudio devices: {exc}") from exc
        return [
            AudioDeviceInfo(
                self.name,
                str(i),
                str(d["name"]),
                int(d["max_input_channels"]),
                int(d["max_output_channels"]),
                int(d["default_samplerate"]),
                i == default_in,
                i == default_out,
            )
            for i, d in enumerate(devices)
        ]

    def open_input(
        self,
        device: AudioDeviceInfo,
        sample_rate: int,
        block_samples: int,
        on_block: BlockCallback,
        on_error: ErrorCallback,
    ) -> _SdInput:
        return _SdInput(_sd(), int(device.device_id), sample_rate, block_samples, on_block,
                        on_error)  # fmt: skip

    def open_output(self, device: AudioDeviceInfo, sample_rate: int) -> _SdOutput:
        return _SdOutput(_sd(), int(device.device_id), sample_rate)
