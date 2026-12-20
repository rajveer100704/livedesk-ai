"""PulseAudio / PipeWire-pulse backend via libpulse (ctypes) and ``pulsectl``.

Why not PortAudio everywhere: Ubuntu's PortAudio 19.6 has no PulseAudio host API.
On WSL2 the only route to the Windows microphone and speaker is the WSLg PulseAudio
server. This backend talks to the server directly:

* **enumeration**: ``pulsectl`` (optional extra ``audio``, MIT licence);
* **capture and playback**: ``libpulse-simple`` through ctypes, in a dedicated thread
  per stream. The server converts to the requested format (16 kHz, mono, s16le), so
  no resampling happens in Python.

Library discovery: the system ``libpulse-simple.so.0`` first. If it is missing (a
minimal WSL image), the libraries unpacked by ``scripts/setup_audio.sh`` into
``.local-libs`` are loaded, or those in ``LIVEDESK_AUDIO_LIBS``.

Opening a *source* starts recording on the server, so nothing here opens a stream
unless a caller explicitly asks for one.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import os
import threading
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from livedesk.adapters.audio.base import AudioDeviceUnavailableError
from livedesk.adapters.audio.devices import (
    AudioDeviceInfo,
    BlockCallback,
    ErrorCallback,
)

PA_SAMPLE_S16LE = 3
PA_STREAM_PLAYBACK = 1
PA_STREAM_RECORD = 2
_NO_VALUE = 0xFFFFFFFF  # (uint32_t) -1: "server default"


class _SampleSpec(ctypes.Structure):
    _fields_ = [("format", ctypes.c_int), ("rate", ctypes.c_uint32), ("channels", ctypes.c_uint8)]


class _BufferAttr(ctypes.Structure):
    _fields_ = [
        ("maxlength", ctypes.c_uint32),
        ("tlength", ctypes.c_uint32),
        ("prebuf", ctypes.c_uint32),
        ("minreq", ctypes.c_uint32),
        ("fragsize", ctypes.c_uint32),
    ]


def _local_lib_dirs() -> list[Path]:
    env = os.environ.get("LIVEDESK_AUDIO_LIBS")
    if env:
        return [Path(p) for p in env.split(os.pathsep) if p]
    root = Path(__file__).resolve().parents[4] / ".local-libs/audio/usr/lib"
    dirs: list[Path] = []
    for triplet in ("x86_64-linux-gnu", "aarch64-linux-gnu"):
        base = root / triplet
        dirs += [base, base / "pulseaudio"]
    return [d for d in dirs if d.is_dir()]


_LIB_LOCK = threading.Lock()
_LIB: Any = None
_LIB_ERROR: str | None = None


def load_libpulse_simple() -> Any:
    """Load libpulse-simple (and libpulse) once. Raises AudioDeviceUnavailableError."""
    global _LIB, _LIB_ERROR
    with _LIB_LOCK:
        if _LIB is not None:
            return _LIB
        if _LIB_ERROR is not None:
            raise AudioDeviceUnavailableError(_LIB_ERROR)
        try:
            lib = ctypes.CDLL("libpulse-simple.so.0", mode=ctypes.RTLD_GLOBAL)
        except OSError:
            lib = _load_from_local_dirs()
        if lib is None:
            _LIB_ERROR = (
                "libpulse is not installed. On Debian/Ubuntu/WSL run scripts/setup_audio.sh "
                "(no sudo), or install libpulse0 with your package manager"
            )
            raise AudioDeviceUnavailableError(_LIB_ERROR)
        _declare(lib)
        _LIB = lib
        return lib


def _load_from_local_dirs() -> Any:
    files = [f for d in _local_lib_dirs() for f in sorted(d.glob("*.so*")) if f.is_file()]
    if not files:
        return None
    pending = list(files)
    # Load in dependency order by retrying: each pass loads what it can (RTLD_GLOBAL),
    # which satisfies the DT_NEEDED entries of the next pass. Stops when no progress.
    while pending:
        progressed = False
        for f in list(pending):
            try:
                ctypes.CDLL(str(f), mode=ctypes.RTLD_GLOBAL)
            except OSError:
                continue
            pending.remove(f)
            progressed = True
        if not progressed:
            break
    try:
        return ctypes.CDLL("libpulse-simple.so.0", mode=ctypes.RTLD_GLOBAL)
    except OSError:
        return None


def _declare(lib: Any) -> None:
    vp, ip = ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
    lib.pa_simple_new.restype = vp
    lib.pa_simple_new.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p,
        ctypes.POINTER(_SampleSpec), vp, ctypes.POINTER(_BufferAttr), ip,
    ]  # fmt: skip
    lib.pa_simple_read.argtypes = [vp, vp, ctypes.c_size_t, ip]
    lib.pa_simple_write.argtypes = [vp, vp, ctypes.c_size_t, ip]
    lib.pa_simple_flush.argtypes = [vp, ip]
    lib.pa_simple_drain.argtypes = [vp, ip]
    lib.pa_simple_free.argtypes = [vp]
    lib.pa_strerror.restype = ctypes.c_char_p
    lib.pa_strerror.argtypes = [ctypes.c_int]


def _strerror(lib: Any, code: int) -> str:
    raw = lib.pa_strerror(code)
    return raw.decode("utf-8", "replace") if raw else f"error {code}"


def _open_simple(
    lib: Any, direction: int, device: str | None, rate: int, stream_name: bytes,
    attr: _BufferAttr,
) -> int:  # fmt: skip
    spec = _SampleSpec(PA_SAMPLE_S16LE, rate, 1)
    err = ctypes.c_int(0)
    handle = lib.pa_simple_new(
        None,
        b"LiveDesk",
        direction,
        device.encode() if device else None,
        stream_name,
        ctypes.byref(spec),
        None,
        ctypes.byref(attr),
        ctypes.byref(err),
    )
    if not handle:
        raise AudioDeviceUnavailableError(
            f"PulseAudio could not open {device or 'the default device'}: "
            f"{_strerror(lib, err.value)}"
        )
    return int(handle)


class _PulseInput:
    """A capture stream: one reader thread calling the blocking ``pa_simple_read``."""

    def __init__(
        self, lib: Any, handle: int, block: int, on_block: BlockCallback, on_error: ErrorCallback
    ) -> None:
        self._lib = lib
        self._handle: int | None = handle
        self._block = block
        self._on_block = on_block
        self._on_error = on_error
        self._run = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._run.set()
        self._thread = threading.Thread(target=self._loop, name="livedesk-pulse-in", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        nbytes = self._block * 2
        buf = ctypes.create_string_buffer(nbytes)
        err = ctypes.c_int(0)
        while self._run.is_set():
            handle = self._handle
            if handle is None:
                return
            if self._lib.pa_simple_read(handle, buf, nbytes, ctypes.byref(err)) < 0:
                if self._run.is_set():
                    self._on_error(
                        AudioDeviceUnavailableError(
                            f"capture failed: {_strerror(self._lib, err.value)}"
                        )
                    )
                return
            pcm = np.frombuffer(buf.raw, dtype="<i2").astype(np.float32) / 32768.0
            self._on_block(pcm)

    def stop(self) -> None:
        self._run.clear()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=1.0)  # a read returns within one block; daemon if wedged

    def close(self) -> None:
        self.stop()
        t = self._thread
        if t is not None and t.is_alive():
            return  # thread still inside pa_simple_read: freeing now would be unsafe
        handle, self._handle = self._handle, None
        if handle is not None:
            self._lib.pa_simple_free(handle)


class _PulseOutput:
    """Playback. ``write`` blocks (worker thread); ``flush`` cancels from any thread.

    Audio is written in ~40 ms pieces with a short server buffer, so a flush takes
    effect within about one piece plus the server latency (bounded, about 100 ms).
    """

    PIECE_MS = 40

    def __init__(self, lib: Any, handle: int, rate: int) -> None:
        self._lib = lib
        self._handle: int | None = handle
        self._rate = rate
        self._cancel = threading.Event()
        self._lock = threading.Lock()  # pa_simple is not thread-safe

    def write(self, samples: NDArray[np.float32]) -> None:
        self._cancel.clear()
        pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
        piece = max(1, self._rate * self.PIECE_MS // 1000)
        err = ctypes.c_int(0)
        for i in range(0, len(pcm), piece):
            if self._cancel.is_set():
                break
            data = pcm[i : i + piece].tobytes()
            with self._lock:
                if self._handle is None:
                    return
                if self._lib.pa_simple_write(self._handle, data, len(data), ctypes.byref(err)) < 0:
                    raise AudioDeviceUnavailableError(
                        f"playback failed: {_strerror(self._lib, err.value)}"
                    )
        with self._lock:
            if self._handle is None:
                return
            if self._cancel.is_set():
                self._lib.pa_simple_flush(self._handle, ctypes.byref(err))
            else:
                self._lib.pa_simple_drain(self._handle, ctypes.byref(err))

    def flush(self) -> None:
        self._cancel.set()

    def close(self) -> None:
        self._cancel.set()
        with self._lock:
            handle, self._handle = self._handle, None
            if handle is not None:
                self._lib.pa_simple_free(handle)


class PulseBackend:
    name = "pulse"

    def available(self) -> tuple[bool, str]:
        try:
            load_libpulse_simple()
        except AudioDeviceUnavailableError as exc:
            return False, str(exc)
        if not (os.environ.get("PULSE_SERVER") or _default_socket_exists()):
            return False, "no PulseAudio server found (PULSE_SERVER unset, no user socket)"
        return True, "ok"

    def list_devices(self) -> list[AudioDeviceInfo]:
        load_libpulse_simple()
        try:
            import pulsectl  # type: ignore[import-untyped,import-not-found,unused-ignore]
        except ImportError:
            # Without pulsectl only the server defaults are addressable.
            return [
                AudioDeviceInfo(self.name, "@DEFAULT_SOURCE@", "Default input", 1, 0, 0, True),
                AudioDeviceInfo(
                    self.name, "@DEFAULT_SINK@", "Default output", 0, 2, 0, False, True
                ),
            ]
        try:
            with pulsectl.Pulse("livedesk-devices") as pa:
                info = pa.server_info()
                out: list[AudioDeviceInfo] = []
                for s in pa.source_list():
                    out.append(
                        AudioDeviceInfo(
                            self.name,
                            s.name,
                            s.description or s.name,
                            s.channel_count,
                            0,
                            int(s.sample_spec.rate),
                            s.name == info.default_source_name,
                        )
                    )
                for s in pa.sink_list():
                    out.append(
                        AudioDeviceInfo(
                            self.name,
                            s.name,
                            s.description or s.name,
                            0,
                            s.channel_count,
                            int(s.sample_spec.rate),
                            False,
                            s.name == info.default_sink_name,
                        )
                    )
                return out
        except pulsectl.PulseError as exc:
            raise AudioDeviceUnavailableError(f"cannot query PulseAudio: {exc}") from exc

    def open_input(
        self,
        device: AudioDeviceInfo,
        sample_rate: int,
        block_samples: int,
        on_block: BlockCallback,
        on_error: ErrorCallback,
    ) -> _PulseInput:
        lib = load_libpulse_simple()
        frag = block_samples * 2  # bytes per block: low-latency fragments
        attr = _BufferAttr(_NO_VALUE, _NO_VALUE, _NO_VALUE, _NO_VALUE, frag)
        dev = None if device.device_id.startswith("@") else device.device_id
        handle = _open_simple(lib, PA_STREAM_RECORD, dev, sample_rate, b"microphone", attr)
        return _PulseInput(lib, handle, block_samples, on_block, on_error)

    def open_output(self, device: AudioDeviceInfo, sample_rate: int) -> _PulseOutput:
        lib = load_libpulse_simple()
        tlength = sample_rate * 2 * 100 // 1000  # ~100 ms server-side buffer
        attr = _BufferAttr(_NO_VALUE, tlength, _NO_VALUE, _NO_VALUE, _NO_VALUE)
        dev = None if device.device_id.startswith("@") else device.device_id
        handle = _open_simple(lib, PA_STREAM_PLAYBACK, dev, sample_rate, b"speech", attr)
        return _PulseOutput(lib, handle, sample_rate)


def _default_socket_exists() -> bool:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        return False
    with contextlib.suppress(OSError):
        return Path(runtime, "pulse", "native").exists()
    return False
