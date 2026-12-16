"""Reading and writing the project's .env file without disturbing the lines the user wrote."""
from __future__ import annotations

import os
import re
from pathlib import Path

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")

# (env name, label, provider id used by keytest)
API_KEYS = [
    ("GROQ_API_KEY", "Groq", "groq"),
    ("GEMINI_API_KEY", "Gemini", "gemini"),
    ("MISTRAL_API_KEY", "Mistral", "mistral"),
]

# Settings shown as checkboxes / dropdowns. restart=True means the engine reads it once when it is first loaded.
SETTINGS = [
    dict(name="MOUSE_SPEED", label="Mouse speed", kind="choice", choices=["safe", "fast"], default="fast", restart=True,
         help="fast is about 3x quicker. Use safe if clicks or scrolls miss."),
    dict(name="OCR_DEVICE", label="OCR device", kind="choice", choices=["auto", "cpu"], default="auto", restart=False,
         help="auto = the GPU if it works, otherwise the CPU."),
    dict(name="OCR_FAST", label="Fast OCR (batched reads)", kind="bool", default="1", restart=False,
         help="Reads the one-line boxes of a letter in one batch."),
    dict(name="BOOST", label="Boost (keep Windows from slowing the bot)", kind="bool", default="1", restart=False,
         help="Higher CPU/GPU priority for this program while the game is in front."),
    dict(name="GROQ_REASONING", label="Groq reasoning level", kind="choice", choices=["low", "medium", "high"], default="low",
         restart=False, help="low costs far fewer tokens."),
    dict(name="MODEL_ROTATE", label="Models that take turns", kind="choice", choices=["all", "1", "2", "3", "4", "5", "6"],
         default="all", restart=False, help="all = every model takes turns; N = only the first N, the rest are a reserve."),
]


def _unquote(v: str) -> str:
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return re.split(r"\s+#", v, maxsplit=1)[0].strip()


def load(path: Path | str) -> dict[str, str]:
    """KEY=VALUE pairs of the file (comments and blank lines ignored). A missing file gives {}."""
    out: dict[str, str] = {}
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError:
        return out
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        m = _LINE.match(line)
        if m:
            out[m.group(1)] = _unquote(m.group(2))
    return out


def apply_to_environ(path: Path | str, override: bool = True) -> dict[str, str]:
    values = load(path)
    for k, v in values.items():
        if override or k not in os.environ:
            os.environ[k] = v
    return values


def update(path: Path | str, values: dict[str, str | None]) -> None:
    """Set (or, with None, remove) keys. Comments, blank lines and unrelated keys stay exactly as they were."""
    path = Path(path)
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines(keepends=True)
    except OSError:
        lines = []
    out: list[str] = []
    seen: set[str] = set()
    for ln in lines:
        m = None if ln.lstrip().startswith("#") else _LINE.match(ln.rstrip("\r\n"))
        if m and m.group(1) in values:
            key = m.group(1)
            seen.add(key)
            if values[key] is not None:
                out.append(f"{key}={values[key]}\n")
            continue
        out.append(ln)
    if out and not out[-1].endswith("\n"):
        out[-1] += "\n"
    for key, v in values.items():
        if key not in seen and v is not None:
            out.append(f"{key}={v}\n")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("".join(out), encoding="utf-8", newline="")
    os.replace(tmp, path)


def mask(secret: str) -> str:
    """For logs and error reports: never show a whole key."""
    if not secret:
        return ""
    return "****" if len(secret) <= 8 else f"{secret[:3]}...{secret[-4:]}"
