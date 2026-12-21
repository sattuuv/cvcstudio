"""Machine-pressure gauge used to pace heavy work.

A background thread samples processor, memory and disk once a second.
Callers ask :func:`busy` / :func:`disk_full` before starting another video
or recording, so a burst of requests queues briefly instead of pushing the
machine over.  Nothing here counts users; it only reads the host.
"""

from __future__ import annotations

import os
import shutil
import sys
import threading
import time

from . import config

# Thresholds (environment-overridable): processor percent above which no
# extra heavy work starts, and the free memory / disk floors in GB.
BUSY_CPU = float(config.env("CLIPVAULT_STUDIO_BUSY_CPU", "82"))
MIN_FREE_RAM_GB = float(config.env("CLIPVAULT_STUDIO_MIN_FREE_RAM_GB", "1.5"))
MIN_FREE_DISK_GB = float(config.env("CLIPVAULT_STUDIO_MIN_FREE_DISK_GB", "3"))

# Latest readings.  Optimistic defaults mean work is allowed until the first
# sample lands; ``at`` is when the disk figure was last refreshed.
_state = {"cpu": 0.0, "ram_free": 99.0, "disk_free": 99.0, "at": 0.0}
_force = None       # test hook: True/False pretends busy/free, None = measure
_started = False
_lock = threading.Lock()
_mach = None        # cached macOS Mach handles: (ctypes, libSystem, host port)


def _mach_numbers(flavor: int, words: int, call: str):
    """Read one Mach host-statistics record as ``words`` 32-bit values.

    macOS has no /proc, so processor and memory figures come from the
    kernel.  The kernel validates the buffer length, hence ``words`` must be
    the record's full width even if only the leading values are used.
    Raises OSError when the kernel refuses.
    """
    global _mach
    if _mach is None:
        import ctypes

        lib = ctypes.CDLL("/usr/lib/libSystem.dylib")
        lib.mach_host_self.restype = ctypes.c_uint
        _mach = (ctypes, lib, lib.mach_host_self())
    ctypes, lib, host = _mach
    buffer = (ctypes.c_uint * words)()
    length = ctypes.c_uint(words)
    if getattr(lib, call)(host, flavor, ctypes.byref(buffer),
                          ctypes.byref(length)) != 0:  # 0 == KERN_SUCCESS
        raise OSError(f"the Mach kernel refused {call}, flavor {flavor}")
    return buffer


def _cpu_times():
    """Cumulative ``(busy, total)`` processor ticks, in a platform unit.

    Only differences between two readings are meaningful.
    """
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        idle, kernel, user = (wintypes.FILETIME() for _ in range(3))
        ctypes.windll.kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))

        def ticks(stamp) -> int:
            return (stamp.dwHighDateTime << 32) | stamp.dwLowDateTime

        total = ticks(kernel) + ticks(user)  # kernel time already includes idle
        return total - ticks(idle), total
    if sys.platform == "darwin":
        # HOST_CPU_LOAD_INFO ticks arrive as user, system, idle, nice.
        counts = _mach_numbers(3, 4, "host_statistics")
        total = counts[0] + counts[1] + counts[2] + counts[3]
        return total - counts[2], total
    with open("/proc/stat", encoding="ascii") as handle:
        fields = [int(value) for value in handle.readline().split()[1:9]]
    # Busy excludes idle (index 3) and iowait (index 4).
    return sum(fields) - fields[3] - fields[4], sum(fields)


def _ram_free_gb() -> float:
    """Memory available for new work, in GB (decimal, like disk figures)."""
    if os.name == "nt":
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = ([("dwLength", ctypes.c_ulong),
                         ("dwMemoryLoad", ctypes.c_ulong)]
                        + [(name, ctypes.c_ulonglong) for name in
                           ("total", "avail", "tpf", "apf", "tv", "av", "aev")])

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(MemoryStatus)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return status.avail / 1e9
    if sys.platform == "darwin":
        # HOST_VM_INFO64 spans 38 words: word 0 is free pages, word 2 is
        # inactive pages.  Inactive pages are reclaimable cache, so the sum
        # matches what Linux reports as MemAvailable.
        words = _mach_numbers(4, 38, "host_statistics64")
        return (words[0] + words[2]) * os.sysconf("SC_PAGESIZE") / 1e9
    with open("/proc/meminfo", encoding="ascii") as handle:
        for line in handle:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1e6  # kB -> GB
    return 99.0


def _sample_cpu(previous):
    """Fold one processor reading into the smoothed average.

    Returns the reading to diff against next time (unchanged on failure, so
    a transient error does not lose the baseline).
    """
    try:
        current = _cpu_times()
    except Exception:  # noqa: BLE001 - unmeasurable host: keep other gauges
        return previous
    if previous is not None:
        busy_delta = current[0] - previous[0]
        total_delta = current[1] - previous[1]
        if total_delta > 0:
            # Exponential smoothing: a one-second spike neither blocks the
            # queue nor admits a flood.
            instant = 100.0 * busy_delta / total_delta
            _state["cpu"] = 0.55 * _state["cpu"] + 0.45 * instant
    return current


def _watch() -> None:
    """Sampling loop: processor/memory every second, disk every ~15s."""
    try:
        previous = _cpu_times()
    except Exception:  # noqa: BLE001 - start without a baseline; retry in loop
        previous = None
    while True:
        time.sleep(1)
        previous = _sample_cpu(previous)
        try:
            _state["ram_free"] = _ram_free_gb()
        except Exception:  # noqa: BLE001
            pass
        try:
            if time.time() - _state["at"] > 15:
                _state["disk_free"] = shutil.disk_usage(config.DATA_DIR).free / 1e9
                _state["at"] = time.time()
        except Exception:  # noqa: BLE001
            pass


def start() -> None:
    """Start the sampling thread once; safe to call from every caller."""
    global _started
    with _lock:
        if not _started:
            _started = True
            threading.Thread(target=_watch, daemon=True, name="load").start()


def busy() -> bool:
    """True while the machine is close to full and extra work should wait."""
    if _force is not None:
        return _force
    start()
    return _state["cpu"] >= BUSY_CPU or _state["ram_free"] < MIN_FREE_RAM_GB


def disk_full() -> bool:
    """True when free disk has fallen below the safety floor."""
    start()
    return _state["disk_free"] < MIN_FREE_DISK_GB


def state() -> dict:
    """Snapshot for dashboards: rounded readings plus the busy verdict."""
    start()
    return {
        "cpu": round(_state["cpu"]),
        "ram_free_gb": round(_state["ram_free"], 1),
        "disk_free_gb": round(_state["disk_free"], 1),
        "busy": busy(),
        "busy_cpu": BUSY_CPU,
    }
