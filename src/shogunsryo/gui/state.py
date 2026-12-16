"""The GUI's own remembered choices (.gui_state.json) and the config fingerprint used by Safe Mode."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from shogunsryo.gui import envfile

DEFAULT_STATE = {
    "dry_run": False,
    "confirm": False,
    "safe_mode": True,
    "force_display": True,
    "watchdog_seconds": 30,
    "verified_hash": "",
}


class GuiState:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = dict(DEFAULT_STATE)
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            self.data.update({k: v for k, v in loaded.items() if k in DEFAULT_STATE})
        except (OSError, ValueError):
            pass

    def __getitem__(self, k):
        return self.data[k]

    def __setitem__(self, k, v):
        self.data[k] = v

    def save(self) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)


def config_hash(env_path: Path, defaults_toml: Path, force_display: bool) -> str:
    """
    A fingerprint of everything that changes what the bot does: the settings in .env (not the API keys, which don't
    change behaviour), the coordinates in defaults.toml, and whether the display is forced.
    """
    env = envfile.load(env_path)
    parts = [f"{s['name']}={env.get(s['name'], s['default'])}" for s in envfile.SETTINGS]
    parts.append(f"force_display={bool(force_display)}")
    try:
        parts.append(Path(defaults_toml).read_text(encoding="utf-8"))
    except OSError:
        parts.append("<no defaults.toml>")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]
