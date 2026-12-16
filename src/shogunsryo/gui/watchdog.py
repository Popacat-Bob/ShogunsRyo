"""The stuck watchdog: raises the alarm when one phase (reading the screen, waiting for the AI...) takes too long."""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Callable


class Watchdog:
    def __init__(self, limit_seconds: float, on_stuck: Callable[[str, float], None],
                 clock: Callable[[], float] = time.monotonic, poll: float = 1.0):
        self.limit = float(limit_seconds)
        self._on_stuck = on_stuck
        self._clock = clock
        self._poll = poll
        self._lock = threading.Lock()
        self._phase: str | None = None
        self._since = 0.0
        self._fired = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.fired_for: tuple[str, float] | None = None

    @contextmanager
    def phase(self, name: str):
        with self._lock:
            self._phase, self._since, self._fired = name, self._clock(), False
        try:
            yield
        finally:
            with self._lock:
                self._phase = None

    def check(self) -> bool:
        """True if the alarm fired just now."""
        if self.limit <= 0:
            return False
        with self._lock:
            if self._phase is None or self._fired:
                return False
            elapsed = self._clock() - self._since
            if elapsed <= self.limit:
                return False
            self._fired = True
            name = self._phase
        self.fired_for = (name, elapsed)
        self._on_stuck(name, elapsed)
        return True

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="watchdog")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self._poll):
            self.check()
