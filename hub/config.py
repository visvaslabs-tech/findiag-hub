"""Load settings from the hub's env file (never in the code or a ZIP)."""
from __future__ import annotations

import os
from pathlib import Path


def load_env_file() -> Path:
    p = Path(os.environ.get("HUB_ENV_FILE") or Path(__file__).resolve().parent.parent.parent / "hub.env")
    try:
        text = p.read_text(encoding="utf-8") if p.exists() else ""
    except OSError:          # the web service reads its settings from systemd instead
        text = ""
    if text:
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return p
