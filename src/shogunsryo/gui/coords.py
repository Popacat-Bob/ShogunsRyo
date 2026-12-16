"""Editing the click points and OCR boxes in defaults.toml without losing its comments."""
from __future__ import annotations

import os
import re
import shutil
import tomllib
from pathlib import Path

_VALUE = re.compile(r"^(?P<pre>\s*(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*)(?P<val>\[[^\]]*\]|-?\d+)(?P<post>.*)$")
_SECTION = re.compile(r"^\s*\[(?P<name>[A-Za-z_][A-Za-z0-9_.]*)\]")


def load(path: Path | str) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def fmt(value) -> str:
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(str(int(v)) for v in value) + "]"
    return str(int(value))


def validate(section: str, key: str, value, screen=(1920, 1080)) -> str | None:
    """None if the value is fine, otherwise what is wrong with it."""
    vals = list(value) if isinstance(value, (list, tuple)) else [value]
    if not vals or any(not isinstance(v, (int, float)) or isinstance(v, bool) for v in vals):
        return "numbers only"
    if section == "Boxes":
        if len(vals) != 4:
            return "a box needs 4 numbers: x0, y0, x1, y1"
        x0, y0, x1, y1 = vals
        if x1 <= x0 or y1 <= y0:
            return "x1 must be greater than x0 and y1 greater than y0"
        if min(vals) < 0 or x1 > screen[0] or y1 > screen[1]:
            return f"must lie inside the {screen[0]}x{screen[1]} reference screen"
    elif section == "Points":
        if any(v < 0 for v in vals):
            return "must not be negative"
        if len(vals) == 2 and (vals[0] > screen[0] or vals[1] > screen[1]):
            return f"must lie inside the {screen[0]}x{screen[1]} reference screen"
    return None


def save(path: Path | str, updates: dict[str, dict]) -> list[str]:
    """
    updates = {"Boxes": {"from": [546, 389, 726, 417], ...}, "Points": {"false_x": 1226, ...}}
    Only the values change; comments and layout stay. A backup is kept as <file>.bak.
    Returns the keys that were changed.
    """
    path = Path(path)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    section = ""
    out, changed = [], []
    for ln in lines:
        m = _SECTION.match(ln)
        if m:
            section = m.group("name")
        v = _VALUE.match(ln.rstrip("\r\n"))
        if v and section in updates and v.group("key") in updates[section]:
            new = fmt(updates[section][v.group("key")])
            if new != v.group("val"):
                ending = ln[len(ln.rstrip("\r\n")):] or "\n"
                ln = f"{v.group('pre')}{new}{v.group('post')}{ending}"
                changed.append(f"{section}.{v.group('key')}")
        out.append(ln)
    text = "".join(out)
    tomllib.loads(text)                      # refuse to write a file that no longer parses
    if changed:
        shutil.copyfile(path, path.with_name(path.name + ".bak"))
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8", newline="")
        os.replace(tmp, path)
    return changed


def ensure_pristine_copy(path: Path | str) -> Path:
    """Keep the shipped values once (defaults.original.toml) so 'Reset' can bring them back."""
    path = Path(path)
    pristine = path.with_name("defaults.original.toml")
    if not pristine.exists():
        shutil.copyfile(path, pristine)
    return pristine


def reset(path: Path | str) -> None:
    path = Path(path)
    shutil.copyfile(ensure_pristine_copy(path), path)
