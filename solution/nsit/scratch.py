"""One session's scratch: what the hooks note during a session (signal names, times, counters).

It lives in the plugin's per-user data folder, outside the repo. It never holds prompt text,
it is scrubbed like everything else, and it is deleted when the session ends. Files left by
sessions that crashed are pruned after a week.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict

from . import scrub
from .project import data_dir

MAX_AGE = 7 * 24 * 3600


def _path(session_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", session_id or "")[:80] or "no-session"
    return data_dir() / "sessions" / f"{safe}.json"


def load(session_id: str) -> Dict[str, Any]:
    try:
        data = json.loads(_path(session_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(session_id: str, data: Dict[str, Any]) -> None:
    path = _path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    clean, _ = scrub.scrub_tree(data)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(clean), encoding="utf-8")
    os.replace(tmp, path)


def delete(session_id: str) -> None:
    try:
        _path(session_id).unlink()
    except OSError:
        pass


def prune(max_age: float = MAX_AGE) -> None:
    folder = data_dir() / "sessions"
    if not folder.is_dir():
        return
    cutoff = time.time() - max_age
    for path in folder.glob("*.json"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass
