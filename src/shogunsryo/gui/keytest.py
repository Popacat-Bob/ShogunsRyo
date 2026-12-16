"""'Test key': asks each provider for its model list. That needs the key but uses no tokens."""
from __future__ import annotations

import urllib.error
import urllib.request

URLS = {
    "groq": ("https://api.groq.com/openai/v1/models", "Authorization", "Bearer {key}"),
    "mistral": ("https://api.mistral.ai/v1/models", "Authorization", "Bearer {key}"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1", "x-goog-api-key", "{key}"),
}


def test_key(provider: str, key: str, timeout: float = 10.0) -> tuple[bool, str]:
    """(works, short message). The key is never put in the message."""
    key = (key or "").strip()
    if not key:
        return False, "No key entered."
    if provider not in URLS:
        return False, f"Unknown provider {provider!r}."
    url, header, fmt = URLS[provider]
    req = urllib.request.Request(url, headers={header: fmt.format(key=key), "Accept": "application/json",
                                               "User-Agent": "ShogunsRyo/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (True, "Key works.") if 200 <= resp.status < 300 else (False, f"Unexpected reply (HTTP {resp.status}).")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return False, f"Rejected (HTTP {e.code}): the key is wrong, or not allowed for this service."
        if e.code == 429:
            return True, "Key works (the service says you are rate limited right now)."
        return False, f"The service answered HTTP {e.code}."
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        return False, f"Could not reach the service: {reason}"
