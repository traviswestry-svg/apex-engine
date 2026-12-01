"""APEX Web Request Memory Attribution v1 — bounded, observational Flask-hook helper.

Opt-in with APEX_WEB_REQUEST_MEMORY_ENABLED=true (default false). One in N
requests is profiled, default N=8. No request/response content or arbitrary
URLs are saved. Snapshot is process-local and only reports sampled requests.
Deltas can reflect concurrent requests and fork/copy-on-write; they are NOT
allocation ownership or evidence of a leak. Neither trading nor routing authority.
"""
from __future__ import annotations

from collections import deque
import os
from pathlib import Path
import threading
import time

SCHEMA = "apex.web_request_memory_attribution.v1"
_LOCK = threading.Lock()
_EVENTS = deque(maxlen=32)
_COUNTS = {"requests_seen": 0, "sampled": 0, "completed": 0, "overlapped": 0,
           "sample_failures": 0}
_ACTIVE = 0
_LAST_IDLE = None
_IDENTITY = None
_ALLOWED_ENDPOINT_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")


def _enabled():
    return os.getenv("APEX_WEB_REQUEST_MEMORY_ENABLED", "false").lower() in ("true", "1", "yes")


def _sample_every():
    try:
        return max(1, min(int(os.getenv("APEX_WEB_REQUEST_MEMORY_SAMPLE_EVERY", "8")), 1000))
    except (ValueError, TypeError):
        return 8


def _process_start_ticks(pid):
    try:
        raw = (Path("/proc") / str(pid) / "stat").read_text(encoding="ascii")
        return int(raw[raw.rfind(")") + 1:].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def _memory():
    """Only current /proc/self, no database reads or process walks."""
    result = {}
    try:
        with Path("/proc/self/status").open(encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    result["rss_kib"] = int(line.split()[1])
                    break
    except (OSError, ValueError, IndexError):
        pass
    try:
        with Path("/proc/self/smaps_rollup").open(encoding="ascii") as fh:
            for line in fh:
                if line.startswith("Private_Dirty:"):
                    result["private_dirty_kib"] = int(line.split()[1])
                    break
    except (OSError, ValueError, IndexError):
        pass
    return result


def _identity():
    pid = os.getpid()
    return (pid, _process_start_ticks(pid))


def _reset_for_fork_locked(identity):
    global _IDENTITY, _ACTIVE, _LAST_IDLE
    if identity != _IDENTITY:
        _IDENTITY = identity
        _ACTIVE = 0
        _LAST_IDLE = None
        _EVENTS.clear()
        for key in _COUNTS:
            _COUNTS[key] = 0


def begin():
    """Call from the EXISTING before_request hook; never raises intentionally."""
    global _ACTIVE
    if not _enabled():
        return None
    identity = _identity()
    with _LOCK:
        _reset_for_fork_locked(identity)
        _COUNTS["requests_seen"] += 1
        _ACTIVE += 1
        overlap = _ACTIVE > 1
        sampled = (_COUNTS["requests_seen"] % _sample_every() == 0)
        if sampled:
            _COUNTS["sampled"] += 1
    before = _memory() if sampled else None
    return {"identity": identity, "sampled": sampled, "overlap": overlap,
            "before": before, "start_ns": time.perf_counter_ns()}


def _endpoint_name(value):
    # Flask request.endpoint is the registered endpoint name, not URL/path.
    if not isinstance(value, str) or not value or len(value) > 120:
        return "UNRESOLVED"
    if not all(c in _ALLOWED_ENDPOINT_CHARS for c in value):
        return "UNRESOLVED"
    return value


def complete(token, *, endpoint=None, status_code=None, elapsed_ms=None):
    """Call from existing last after_request hook; returns no response data."""
    global _ACTIVE, _LAST_IDLE
    if token is None or not isinstance(token, dict):
        return
    identity = _identity()
    if identity != token.get("identity"):
        return
    after = _memory() if token.get("sampled") else None
    with _LOCK:
        _reset_for_fork_locked(identity)
        overlap = bool(token.get("overlap")) or _ACTIVE > 1
        _ACTIVE = max(0, _ACTIVE - 1)
        if not token.get("sampled"):
            return
        _COUNTS["completed"] += 1
        if overlap:
            _COUNTS["overlapped"] += 1
        before = token.get("before") or {}
        if not before or not after:
            _COUNTS["sample_failures"] += 1
        duration = elapsed_ms
        if duration is None:
            duration = (time.perf_counter_ns() - token["start_ns"]) / 1e6
        row = {"endpoint": _endpoint_name(endpoint),
               "status_code": int(status_code) if isinstance(status_code, int) else None,
               "duration_ms": round(max(0.0, float(duration)), 2),
               "pid": identity[0], "process_start_ticks": identity[1],
               "concurrent_requests_observed": overlap,
               "interpretation": "CONCURRENT_CORRELATION" if overlap else "REQUEST_WINDOW_CORRELATION"}
        for key in ("rss_kib", "private_dirty_kib"):
            first, last = before.get(key), (after or {}).get(key)
            row[key + "_before"] = first
            row[key + "_after"] = last
            row[key + "_delta"] = (last - first) if first is not None and last is not None else None
        _EVENTS.append(row)
        if _ACTIVE == 0:
            # Post-response-hook, not guaranteed post-transmission or free of allocations.
            _LAST_IDLE = {"rss_kib": (after or {}).get("rss_kib"),
                          "private_dirty_kib": (after or {}).get("private_dirty_kib"),
                          "meaning": "NO_OTHER_REQUEST_ACTIVE_AT_HOOK_EXIT"}


def snapshot():
    """Read-only, bounded scalar report for /health. No request records retained elsewhere."""
    if not _enabled():
        return {"schema": SCHEMA, "status": "DISABLED", "enabled": False,
                "enable_env": "APEX_WEB_REQUEST_MEMORY_ENABLED", "read_only": True,
                "execution_authority": False, "decision_authority": False}
    identity = _identity()
    with _LOCK:
        _reset_for_fork_locked(identity)
        return {"schema": SCHEMA, "status": "OBSERVING" if _EVENTS else "NO_SAMPLES_YET",
                "enabled": True, "read_only": True, "execution_authority": False,
                "decision_authority": False, "db_reads": False,
                "sample_every": _sample_every(), "max_history": _EVENTS.maxlen,
                "pid": identity[0], "process_start_ticks": identity[1],
                "active_requests": _ACTIVE, "counts": dict(_COUNTS),
                "latest_idle_hook_sample": dict(_LAST_IDLE) if _LAST_IDLE else None,
                "recent_samples": [dict(e) for e in _EVENTS],
                "limitations": ["Request deltas include concurrent thread and other process activity",
                                "Private dirty includes copy-on-write and temporary allocations",
                                "Hook exit is before streaming/transmission and cleanup",
                                "No leak, allocator ownership, or persistent retention proven",
                                "Process-local history resets after worker recycling"]}
