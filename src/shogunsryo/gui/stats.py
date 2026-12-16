"""Counting what a run did."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


def classify_result(left: str) -> str:
    """The game's result line: 'Correct. Deny was right.' / 'Wrong. The right answer was Grant.'"""
    low = (left or "").strip().lower()
    if low.startswith("correct"):
        return "success"
    if low.startswith("wrong"):
        return "failed"
    return "unknown"


@dataclass
class RunStats:
    started: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    ended: str | None = None
    dry_run: bool = False
    letters: int = 0
    succeeded: int = 0       # the game said the verdict was right
    failed: int = 0          # the game said it was wrong, or the engine hit an error
    skipped: int = 0         # read but not answered (dry run, or you skipped it)
    unverified: int = 0      # answered, but the result line couldn't be read
    models: dict = field(default_factory=dict)
    tokens_in: int = 0
    tokens_out: int = 0
    errors: list = field(default_factory=list)
    stop_reason: str = ""

    def record_letter(self, outcome: str, model: str = "", usage: dict | None = None) -> None:
        """outcome: success | failed | skipped | unknown"""
        self.letters += 1
        if outcome == "success":
            self.succeeded += 1
        elif outcome == "failed":
            self.failed += 1
        elif outcome == "skipped":
            self.skipped += 1
        else:
            self.unverified += 1
        if model:
            self.models[model] = self.models.get(model, 0) + 1
        u = usage or {}
        self.tokens_in += int(u.get("in", 0) or 0)
        self.tokens_out += int(u.get("out", 0) or 0)

    def record_error(self, text: str) -> None:
        self.failed += 1
        if len(self.errors) < 50:
            self.errors.append(text[:300])

    @property
    def success_rate(self) -> float | None:
        judged = self.succeeded + self.failed
        return self.succeeded / judged if judged else None

    def summary_line(self) -> str:
        extra = f" (+{self.unverified} unverified)" if self.unverified else ""
        return f"{self.succeeded} succeeded, {self.skipped} skipped, {self.failed} failed{extra}"

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["success_rate"] = None if self.success_rate is None else round(self.success_rate, 3)
        return d
