"""Service metrics of this replica, compared with the SLA in the administrator's panel.

Kept in memory: each replica reports its own numbers and they restart with the process.
On the cluster (WP4/WP5) they are to be aggregated by an external monitor.
"""
import threading
import time
from collections import deque

import numpy as np

from common.config import SLA_RELIABILITY, SLA_RESPONSE_TIME_S

EXCLUDED_PREFIXES = ("/static", "/health", "/ready")   # probes and assets are not user requests


class Metrics:
    def __init__(self, window: int = 20000):
        self._lock = threading.Lock()
        self._durations = deque(maxlen=window)   # most recent requests
        self.started = time.time()
        self.total = 0
        self.server_errors = 0

    def record(self, path: str, status: int, seconds: float) -> None:
        if path.startswith(EXCLUDED_PREFIXES):
            return
        with self._lock:
            self.total += 1
            self.server_errors += status >= 500
            self._durations.append(seconds)

    def snapshot(self) -> dict:
        with self._lock:
            d = np.asarray(self._durations, dtype=float)
            total, errors = self.total, self.server_errors
        reliability = 1.0 - errors / total if total else None
        p50 = float(np.percentile(d, 50)) if d.size else None
        p99 = float(np.percentile(d, 99)) if d.size else None
        return {
            "uptime_seconds": time.time() - self.started,
            "requests": total,
            "server_errors": errors,
            "reliability": reliability,
            "reliability_target": SLA_RELIABILITY,
            "reliability_ok": None if reliability is None else reliability >= SLA_RELIABILITY,
            "response_time_p50_s": p50,
            "response_time_p99_s": p99,
            "response_time_target_s": SLA_RESPONSE_TIME_S,
            "response_time_ok": None if p99 is None else p99 <= SLA_RESPONSE_TIME_S,
            "window": int(d.size),
        }
