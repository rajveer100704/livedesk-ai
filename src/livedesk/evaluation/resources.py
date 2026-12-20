"""Sample CPU and memory of this process and all its descendants (Chromium included).

Linux /proc only (returns no samples elsewhere). CPU is reported as a percentage of
one logical CPU, so 4 busy cores read as 400 %.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

_TICK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
_PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096


def _tree(root: int) -> list[int]:
    children: dict[int, list[int]] = {}
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            stat = (d / "stat").read_text()
        except OSError:
            continue
        ppid = int(stat[stat.rindex(")") + 2 :].split()[1])
        children.setdefault(ppid, []).append(int(d.name))
    out, todo = [], [root]
    while todo:
        pid = todo.pop()
        out.append(pid)
        todo.extend(children.get(pid, ()))
    return out


def tree_usage(root: int | None = None) -> tuple[float, int, int]:
    """(CPU seconds, RSS bytes, process count) of ``root`` and its descendants."""
    cpu_ticks = rss_pages = n = 0
    for pid in _tree(root or os.getpid()):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            statm = Path(f"/proc/{pid}/statm").read_text()
        except OSError:
            continue
        fields = stat[stat.rindex(")") + 2 :].split()
        cpu_ticks += int(fields[11]) + int(fields[12])  # utime + stime
        if pid == (root or os.getpid()):
            # + cutime + cstime: CPU of children that already exited and were reaped.
            # Without it, a step run as a subprocess reads as ~0 % once it ends.
            cpu_ticks += int(fields[13]) + int(fields[14])
        rss_pages += int(statm.split()[1])
        n += 1
    return cpu_ticks / _TICK, rss_pages * _PAGE, n


def tree_pss_bytes(root: int | None = None) -> int | None:
    """Proportional set size of the tree: shared pages split between their users, so
    unlike summed RSS it does not count Chromium's shared memory once per process."""
    total, seen = 0, False
    for pid in _tree(root or os.getpid()):
        try:
            text = Path(f"/proc/{pid}/smaps_rollup").read_text()
        except OSError:
            continue
        for line in text.splitlines():
            if line.startswith("Pss:"):
                total += int(line.split()[1]) * 1024
                seen = True
                break
    return total if seen else None


class ResourceSampler:
    def __init__(self, interval_s: float = 0.2) -> None:
        self.interval_s = interval_s
        self.rss_mb: list[float] = []
        self.procs: list[int] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cpu0 = self._t0 = self._cpu1 = self._t1 = 0.0
        self.available = Path("/proc/self/stat").exists()

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            _, rss, n = tree_usage()
            self.rss_mb.append(rss / 2**20)
            self.procs.append(n)

    def __enter__(self) -> ResourceSampler:
        if self.available:
            self._cpu0, _, _ = tree_usage()
            self._t0 = time.perf_counter()
            self._thread = threading.Thread(target=self._run, name="resource-sampler",
                                            daemon=True)  # fmt: skip
            self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self._thread is not None:
            self._stop.set()
            self._thread.join()
            self._cpu1, _, _ = tree_usage()
            self._t1 = time.perf_counter()

    def summary(self) -> dict[str, Any]:
        if not self.available or not self.rss_mb:
            return {"available": False}
        wall = self._t1 - self._t0
        return {
            "available": True,
            "wall_s": round(wall, 2),
            "cpu_s": round(self._cpu1 - self._cpu0, 2),
            "cpu_percent_of_one_core_mean": round(100 * (self._cpu1 - self._cpu0) / wall, 1),
            "rss_mb_peak": round(max(self.rss_mb), 1),
            "rss_mb_mean": round(sum(self.rss_mb) / len(self.rss_mb), 1),
            "processes_peak": max(self.procs),
            "samples": len(self.rss_mb),
            "note": "this process and all descendants (e.g. Chromium); sampled every "
            f"{self.interval_s} s",
        }
