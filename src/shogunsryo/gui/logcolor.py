"""Which colour a line of the live log gets."""
from __future__ import annotations

COLORS = {          # tag -> text colour (the log pane has a dark background)
    "error": "#ff6b6b",
    "warn": "#ffb454",
    "reading": "#5ec8ff",
    "ai": "#c792ea",
    "click": "#f2e94e",
    "good": "#7ee787",
    "bad": "#ff7b72",
    "dim": "#8b949e",
    "info": "#d0d7de",
}


def classify(line: str) -> str:
    s = line.strip()
    low = s.lower()
    if s.startswith(("ERROR", "CRITICAL", "Traceback")) or "failed to" in low[:40]:
        return "error"
    if s.startswith("WARN"):
        return "warn"
    if s.startswith("RESULT"):
        if "correct" in low and "wrong" not in low:
            return "good"
        if "wrong" in low or "missed" in low:
            return "bad"
        return "info"
    if s.startswith(("MODEL:", "SCORE")):
        return "ai"
    if s.startswith(("CLAIMS", "DRY-RUN", "CONFIRM")):
        return "click"
    if s.startswith("INFO: New letter") or "reading" in low[:30]:
        return "reading"
    if s.startswith(("TIMING", "INFO: waiting")):
        return "dim"
    if s.startswith(("ALERT", "SAFE MODE", "--- ")):
        return "warn"
    return "info"
