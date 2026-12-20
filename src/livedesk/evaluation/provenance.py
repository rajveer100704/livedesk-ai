"""Run provenance for benchmark results: what ran, where, from which commit.

Records enough to reproduce or to discount a result: the commit (and whether the
tree was dirty), the machine, package versions, the command line, seeds and trial
counts. Environment values are never recorded, only which LiveDesk variables were
set, so a key or password cannot leak into a results file.
"""

from __future__ import annotations

import importlib.metadata as md
import os
import platform
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

PACKAGES = ("livedesk", "numpy", "playwright", "faster-whisper", "ctranslate2",
            "onnxruntime", "piper-tts", "fastapi", "sqlalchemy")  # fmt: skip


def _git(*args: str) -> str | None:
    try:
        out = subprocess.run(["git", *args], capture_output=True, text=True, timeout=10,
                             check=True)  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip()


def git_state() -> dict[str, Any]:
    status = _git("status", "--porcelain", "--untracked-files=no")
    return {
        "commit": _git("rev-parse", "HEAD"),
        "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": None if status is None else bool(status),
        "dirty_files": None if not status else [ln[3:] for ln in status.splitlines()][:50],
    }


def machine() -> dict[str, Any]:
    cpu = platform.processor() or platform.machine()
    mem_gb = None
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
        mem_gb = round(int(Path("/proc/meminfo").read_text().split()[1]) / 1024**2, 1)
    except (OSError, ValueError, IndexError):
        pass
    release = platform.release()
    return {
        "cpu": cpu,
        "logical_cpus": os.cpu_count(),
        "memory_gb": mem_gb,
        "os": platform.platform(),
        "wsl2": "microsoft-standard-wsl2" in release.lower(),
        "gpu_used": False,  # every engine here runs on CPU
    }


def versions() -> dict[str, str | None]:
    out: dict[str, str | None] = {"python": platform.python_version()}
    for pkg in PACKAGES:
        try:
            out[pkg] = md.version(pkg)
        except md.PackageNotFoundError:
            out[pkg] = None
    return out


def provenance(**extra: Any) -> dict[str, Any]:
    return {
        "timestamp_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "git": git_state(),
        "machine": machine(),
        "versions": versions(),
        "command": [Path(sys.argv[0]).name, *sys.argv[1:]],
        "livedesk_env_set": sorted(k for k in os.environ if k.startswith("LIVEDESK_")),
        "anthropic_key_present": bool(os.environ.get("ANTHROPIC_API_KEY")),
        **extra,
    }
