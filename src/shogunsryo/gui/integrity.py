"""The integrity check: are the files, packages, rights and settings the bot needs all in place?"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from shogunsryo.gui import envfile


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    level: str = "error"      # what a failure means: error | warn | info

    @property
    def mark(self) -> str:
        return "OK  " if self.ok else {"error": "FAIL", "warn": "WARN", "info": "INFO"}[self.level]


REQUIRED_FILES = [
    "config/defaults.toml",
    "config/ui/title_letter.png",
    "config/ui/title_start.png",
    "config/ui/start_button.png",
    "main.py", "Controller.py", "DocCore.py", "DecisionModel.py",
    "utils/ProcessControls.py", "utils/ScreenCapture.py", "utils/Scale.py", "utils/TextExtractor.py",
]

# import name -> name to install
PACKAGES = [
    ("paddleocr", "paddleocr"), ("paddle", "paddlepaddle / paddlepaddle-gpu"), ("cv2", "opencv-contrib-python"),
    ("numpy", "numpy"), ("mss", "mss"), ("pynput", "pynput"), ("pyautogui", "pyautogui"), ("win32api", "pywin32"),
    ("psutil", "psutil"), ("customtkinter", "customtkinter"), ("PIL", "pillow"), ("google.genai", "google-genai"),
    ("groq", "groq"),
]


def _has(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def run_checks(project_root: Path, *, screen: tuple[int, int] | None = None, roblox_running: bool | None = None) -> list[Check]:
    root = Path(project_root)
    pkg = root / "src" / "shogunsryo"
    out: list[Check] = []

    missing = [f for f in REQUIRED_FILES if not (pkg / f).exists()]
    out.append(Check("Project files", not missing,
                     "all present" if not missing else "missing: " + ", ".join(missing) + " (re-extract the zip over the folder)"))

    env = envfile.load(root / ".env")
    have = [label for k, label, _ in envfile.API_KEYS if env.get(k)]
    out.append(Check("API keys (.env)", bool(have),
                     ("keys set for: " + ", ".join(have)) if have else "no key saved yet (Config tab)"))

    v = sys.version_info
    out.append(Check("Python", v >= (3, 12), f"{v.major}.{v.minor}.{v.micro}" + ("" if v >= (3, 12) else " (the project needs 3.12; run it with run_gui.bat, which uses uv)")))

    for mod, pip_name in PACKAGES:
        out.append(Check(f"Package {mod}", _has(mod), "installed" if _has(mod) else f"not found; install: {pip_name} (run  uv sync)"))

    models = Path.home() / ".paddlex" / "official_models"
    if not models.exists():
        out.append(Check("OCR models", True, "not downloaded yet; they download on the first run (needs internet)", "info"))
    else:
        unreadable = [str(p.parent.name) for p in models.glob("*/inference.yml") if not os.access(p, os.R_OK)]
        out.append(Check("OCR models readable", not unreadable,
                         "readable" if not unreadable else "not readable: " + ", ".join(unreadable) + " (run as administrator, or run fix_permissions.bat)"))

    out.append(Check("Tesseract", True, "not needed: this project reads text with PaddleOCR (checked above)", "info"))

    if sys.platform == "win32":
        try:
            import ctypes
            admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            admin = False
        out.append(Check("Administrator rights", admin, "yes" if admin else "no: Roblox ignores clicks from a normal program (use run_gui.bat)", "warn"))

    if screen:
        out.append(Check("Screen size", screen == (1920, 1080), f"{screen[0]}x{screen[1]}" + ("" if screen == (1920, 1080) else " (the bot is designed for 1920x1080; tick 'Force 1920x1080' or set it in Windows)"), "warn"))

    if roblox_running is not None:
        out.append(Check("Roblox", roblox_running, "running" if roblox_running else "not running (start the game and open the Petitions Desk)", "warn"))

    for sub in ("sessions", "backups", "src/shogunsryo/log"):
        d = root / sub
        try:
            d.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=d):
                pass
            out.append(Check(f"Can write to {sub}/", True, "yes"))
        except OSError as e:
            out.append(Check(f"Can write to {sub}/", False, f"no: {e}"))
    return out


def format_checks(checks: list[Check]) -> str:
    bad = [c for c in checks if not c.ok and c.level == "error"]
    warn = [c for c in checks if not c.ok and c.level == "warn"]
    lines = [f"[{c.mark}] {c.name}: {c.detail}" for c in checks]
    lines.append("")
    lines.append("Everything needed is in place." if not bad else f"{len(bad)} problem(s) must be fixed before running.")
    if warn:
        lines.append(f"{len(warn)} warning(s) worth a look.")
    return "\n".join(lines)
