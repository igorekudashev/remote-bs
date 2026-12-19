"""Host monotonic time only. Never mix Android uptime with these timestamps."""
from contextlib import contextmanager, suppress
from contextvars import ContextVar
import json
import time


_trace = ContextVar("whpx_startup", default=None)


@contextmanager
def record(directory, origin):
    token = _trace.set((directory / "startup.json", origin, {}))
    try:
        mark("session")
        yield
    finally:
        _trace.reset(token)


def mark(stage, at=None):
    trace = _trace.get()
    if trace is None:
        return
    path, origin, times = trace
    if stage not in times:
        times[stage] = round((time.perf_counter() if at is None else at) - origin, 4)
        with suppress(OSError):
            part = path.with_suffix(".tmp")
            part.write_text(json.dumps({"host_seconds": times}, indent=2))
            part.replace(path)


class MenuEstimate:
    """Track one connection's startup without treating a loading frame as a menu."""
    def __init__(self):
        self.samples = 0
        self.first = self.last = None

    def observe(self, data):
        if self.samples == 5 or _trace.get() is None:
            return
        now = time.perf_counter()
        if self.last is not None and now - self.last > 1.5:
            self.samples = 0
        self.last = now
        if (data.get("game_fps", 0) < 50 or not 0 < data.get("sf_period_hz", 0) < 80
                or data.get("nonzero_pcm", 0) < 30 or data.get("window_paused")):
            self.samples = 0
            return
        if not self.samples:
            self.first = now
        self.samples += 1
        if self.samples == 5:
            mark("menu_estimate", self.first)
            mark("menu_five_samples", now)
