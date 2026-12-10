"""One writer at a time: hooks and the MCP server can run at the same moment."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import tempfile
from pathlib import Path
from typing import Iterator


@contextlib.contextmanager
def project_lock(root: Path) -> Iterator[None]:
    """Hold an exclusive lock for this project while reading and writing its files.

    The lock file lives in the system temp folder, never in the project."""
    folder = Path(tempfile.gettempdir()) / "never-say-it-twice-locks"
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha1(str(root.resolve()).encode("utf-8")).hexdigest()[:16] + ".lock"
    with open(folder / name, "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
