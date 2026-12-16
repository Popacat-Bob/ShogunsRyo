"""'Copy error report': config + the error + the last log lines, with every API key masked."""
from __future__ import annotations

import platform
import sys
from datetime import datetime

from shogunsryo.gui import envfile


def build_report(env: dict, settings_view: dict, trace: str, log_lines: list[str], extras: dict | None = None,
                 n_lines: int = 20) -> str:
    key_names = {k for k, _, _ in envfile.API_KEYS}
    masked_env = {k: (envfile.mask(v) if k in key_names else v) for k, v in env.items()}
    secrets = [v for k, v in env.items() if k in key_names and v]

    def scrub(text: str) -> str:               # a key must never leak through a log line either
        for s in secrets:
            text = text.replace(s, envfile.mask(s))
        return text

    out = [
        "=== ShogunsRyo error report ===",
        f"Time: {datetime.now().isoformat(timespec='seconds')}",
        f"Python: {sys.version.split()[0]} | {platform.platform()}",
        "",
        "--- Settings (.env, keys masked) ---",
        *[f"{k}={v}" for k, v in sorted(masked_env.items())],
        "",
        "--- GUI choices ---",
        *[f"{k}={v}" for k, v in settings_view.items()],
    ]
    if extras:
        out += ["", "--- Extra ---", *[f"{k}: {v}" for k, v in extras.items()]]
    out += ["", "--- Last error ---", scrub(trace.strip()) if trace and trace.strip() else "(no error recorded)",
            "", f"--- Last {n_lines} log lines ---", *[scrub(l) for l in log_lines[-n_lines:]]]
    return "\n".join(out)
