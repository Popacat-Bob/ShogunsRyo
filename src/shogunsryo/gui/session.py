"""
The crash-safe session mirror: sessions/<timestamp>/ gets every log line and every screenshot as it happens,
a summary.json that is rewritten (atomically) after every letter, and on close the whole folder is zipped into backups/.
"""
from __future__ import annotations

import json
import os
import shutil
import zipfile
from datetime import datetime
from pathlib import Path


def _atomic_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


class Session:
    def __init__(self, sessions_root: Path, backups_root: Path, name: str | None = None):
        base = name or datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        self.name, n = base, 1
        while (Path(sessions_root) / self.name).exists():     # two runs in the same second must not share a folder
            n += 1
            self.name = f"{base}_{n}"
        self.dir = Path(sessions_root) / self.name
        self.backups_root = Path(backups_root)
        (self.dir / "screens").mkdir(parents=True, exist_ok=True)
        self.backups_root.mkdir(parents=True, exist_ok=True)
        self._log = open(self.dir / "log.txt", "a", encoding="utf-8", buffering=1)   # one line at a time: nothing is lost in a crash
        self._rounds_offset = 0
        self._closed = False
        self.letters = 0

    # ---- while running -----------------------------------------------------------------
    def log(self, line: str) -> None:
        if not self._closed:
            self._log.write(line.rstrip("\n") + "\n")

    def save_letter(self, src_dir: Path) -> None:
        """Copy the latest letter/result pictures (and any new rounds.jsonl lines) the engine wrote into the session."""
        self.letters += 1
        src_dir = Path(src_dir)
        for src_name, tag in (("last_letter.png", "letter"), ("last_result.png", "result")):
            src = src_dir / src_name
            if src.exists():
                try:
                    shutil.copyfile(src, self.dir / "screens" / f"{self.letters:04d}_{tag}.png")
                except OSError:
                    pass
        rounds = src_dir / "rounds.jsonl"
        if rounds.exists():
            try:
                with open(rounds, "rb") as f:
                    f.seek(self._rounds_offset)
                    new = f.read()
                    self._rounds_offset = f.tell()
                if new:
                    with open(self.dir / "rounds.jsonl", "ab") as out:
                        out.write(new)
            except OSError:
                pass

    def write_summary(self, data: dict, status: str = "running") -> None:
        _atomic_json(self.dir / "summary.json", {**data, "status": status, "session": self.name})

    # ---- closing -----------------------------------------------------------------------
    def close(self, data: dict, status: str = "finished") -> Path | None:
        """Final summary, then zip the folder into backups/. Returns the zip's path (or None if zipping failed)."""
        if self._closed:
            return None
        self.write_summary(data, status)
        self._closed = True
        self._log.close()
        return zip_session(self.dir, self.backups_root)


def zip_session(session_dir: Path, backups_root: Path) -> Path | None:
    session_dir, backups_root = Path(session_dir), Path(backups_root)
    target = backups_root / f"{session_dir.name}.zip"
    try:
        backups_root.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(session_dir.rglob("*")):
                if p.is_file():
                    z.write(p, Path(session_dir.name) / p.relative_to(session_dir))
        return target
    except OSError:
        return None


def list_runs(sessions_root: Path) -> list[dict]:
    """Newest first: one dict per session folder that has a summary."""
    runs = []
    root = Path(sessions_root)
    if not root.exists():
        return runs
    for d in sorted((p for p in root.iterdir() if p.is_dir()), reverse=True):
        try:
            data = json.loads((d / "summary.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {"status": "unknown"}
        data["session"] = d.name
        data["path"] = str(d)
        runs.append(data)
    return runs


def describe_run(run: dict) -> str:
    rate = run.get("success_rate")
    models = run.get("models") or {}
    used = ", ".join(f"{m} x{n}" for m, n in models.items()) or "none"
    lines = [
        f"Run:        {run.get('session', '?')}  ({run.get('status', '?')})",
        f"Started:    {run.get('started', '?')}",
        f"Ended:      {run.get('ended') or '-'}",
        f"Mode:       {'DRY RUN (no clicks)' if run.get('dry_run') else 'live'}",
        f"Questions answered: {run.get('letters', 0)}",
        f"Results:    {run.get('succeeded', 0)} succeeded, {run.get('skipped', 0)} skipped, {run.get('failed', 0)} failed, {run.get('unverified', 0)} unverified",
        f"Success rate: {'n/a' if rate is None else f'{rate:.0%}'}",
        f"APIs / models used: {used}",
        f"Tokens:     {run.get('tokens_in', 0):,} in / {run.get('tokens_out', 0):,} out",
    ]
    if run.get("stop_reason"):
        lines.append(f"Stopped because: {run['stop_reason']}")
    for e in (run.get("errors") or [])[:5]:
        lines.append(f"  error: {e}")
    return "\n".join(lines)


def recover_orphans(sessions_root: Path, backups_root: Path) -> list[str]:
    """Sessions still marked 'running' belong to a run that was killed: mark them crashed and zip them."""
    fixed = []
    for run in list_runs(sessions_root):
        if run.get("status") != "running":
            continue
        d = Path(run["path"])
        data = {k: v for k, v in run.items() if k not in ("path", "status", "session")}
        data["stop_reason"] = data.get("stop_reason") or "the program closed unexpectedly"
        data["ended"] = data.get("ended") or "unknown"
        _atomic_json(d / "summary.json", {**data, "status": "crashed", "session": d.name})
        zip_session(d, backups_root)
        fixed.append(d.name)
    return fixed
