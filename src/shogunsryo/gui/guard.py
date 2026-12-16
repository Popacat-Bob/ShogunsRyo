"""
A wrapper around the engine's mouse/keyboard object (ProcessControls.PC) that adds:
  * stopping: the Stop button takes effect at the very next mouse action;
  * the coordinate bounds check: a click whose target is outside the screen is refused;
  * dry-run: the click is NOT made; the place it would be made is highlighted instead.
Everything else is passed straight through to the real object.
"""
from __future__ import annotations

import threading
from typing import Callable


class AbortRun(BaseException):
    """Raised inside the engine to stop it. A BaseException, so the engine's own `except Exception` can't swallow it."""


class ClickBlocked(RuntimeError):
    """A click target was outside the screen (usually a wrong coordinate in the config)."""


def _xy(c) -> tuple[float, float]:
    return (c.x, c.y) if hasattr(c, "x") else (c[0], c[1])


class ClickGuard:
    def __init__(
        self,
        inner,
        *,
        screen_fn: Callable[[], tuple[int, int]],
        scale_fn: Callable[[], tuple[float, float]],
        stop_event: threading.Event | None = None,
        dry_run_fn: Callable[[], bool] = lambda: False,
        highlight_fn: Callable[[list[tuple[int, int, int, int]], str], None] | None = None,
        log: Callable[[str], None] = print,
    ):
        self._inner = inner
        self._screen_fn = screen_fn
        self._scale_fn = scale_fn
        self._stop = stop_event
        self._dry = dry_run_fn
        self._highlight = highlight_fn
        self._log = log
        self.blocked = 0
        self.dry_clicks = 0

    # ---- helpers -----------------------------------------------------------------------
    def to_screen(self, c) -> tuple[int, int]:
        x, y = _xy(c)
        sx, sy = self._scale_fn()
        return round(x * sx), round(y * sy)

    @staticmethod
    def rect_around(x: int, y: int, half_w: int = 26, half_h: int = 16) -> tuple[int, int, int, int]:
        return x - half_w, y - half_h, x + half_w, y + half_h

    def _check_stop(self) -> None:
        if self._stop is not None and self._stop.is_set():
            raise AbortRun()

    def check_bounds(self, c, what: str = "click") -> tuple[int, int]:
        x, y = self.to_screen(c)
        w, h = self._screen_fn()
        if not (0 <= x < w and 0 <= y < h):
            self.blocked += 1
            rx, ry = _xy(c)
            raise ClickBlocked(f"{what} target ({x}, {y}) is outside the {w}x{h} screen "
                               f"(config point {rx:g}, {ry:g}). Check the coordinates.")
        return x, y

    # ---- the guarded actions -------------------------------------------------------------
    def click(self, c=None, n: int = 1, hold: float | None = None):
        self._check_stop()
        if c is None:
            if self._dry():
                self._log("DRY-RUN: would click at the current mouse position")
                return None
            return self._inner.click(c, n, hold)
        x, y = self.check_bounds(c, "Click")
        if self._dry():
            self.dry_clicks += 1
            self._log(f"DRY-RUN: would click at ({x}, {y})")
            if self._highlight:
                self._highlight([self.rect_around(x, y)], "click")
            return None
        return self._inner.click(c, n, hold)

    def move_to(self, c, *args, **kwargs):
        self._check_stop()
        self.check_bounds(c, "Mouse move")
        return self._inner.move_to(c, *args, **kwargs)

    def scroll(self, clicks, c=None, *args, **kwargs):
        self._check_stop()
        if c is not None:
            self.check_bounds(c, "Scroll")
        return self._inner.scroll(clicks, c, *args, **kwargs)     # scrolling only reads; it is allowed in a dry run

    def ktap(self, key, *args, **kwargs):
        self._check_stop()
        if self._dry():
            self._log(f"DRY-RUN: would press key {getattr(key, 'char', key)!r}")
            return None
        return self._inner.ktap(key, *args, **kwargs)

    def __getattr__(self, name):          # focus(), keyb, ... : the real object
        return getattr(self._inner, name)
