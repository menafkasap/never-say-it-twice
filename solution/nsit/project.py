"""Where things live: the project root, the plugin's own files, and small git helpers."""

from __future__ import annotations

import datetime as _dt
import getpass
import os
import subprocess
import tempfile
from pathlib import Path
from typing import List, Optional

LEDGER_REL = ".claude/never-say-it-twice/ledger.json"
RULES_REL = ".claude/rules"


def find_root(start: Optional[str] = None) -> Path:
    """The project root.

    Hooks and the MCP server get CLAUDE_PROJECT_DIR from Claude Code. The CLI may run
    without it, so it walks up to a folder that already holds the ledger, then to the
    git top level, and otherwise settles for the current folder.
    """
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    if env and start is None:
        return Path(env).resolve()
    here = Path(start or os.getcwd()).resolve()
    for folder in (here, *here.parents):
        if (folder / LEDGER_REL).is_file():
            return folder
    top = git(here, "rev-parse", "--show-toplevel")
    return Path(top.strip()).resolve() if top else here


def git(root: Path, *args: str, timeout: float = 5.0) -> Optional[str]:
    """Run git in root. Returns stdout, or None when git is missing or the command fails."""
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def git_input(root: Path, data: str, *args: str, timeout: float = 10.0) -> Optional[str]:
    """Run git in root with data on stdin. Returns stdout, or None when it fails."""
    try:
        done = subprocess.run(["git", "-C", str(root), *args], input=data, capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def busy(root: Path) -> bool:
    """Is git in the middle of a merge, rebase, cherry-pick or revert? Then files are left alone."""
    folder = (git(root, "rev-parse", "--git-dir") or "").strip()
    if not folder:
        return False
    here = root / folder  # git gives it relative to root, or absolute
    return any((here / name).exists()
               for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"))


def tracked_files(root: Path) -> List[str]:
    """Files in the project as POSIX paths relative to root: git's tracked and untracked
    (not ignored) files, or a bounded walk of the folder when it isn't a git repo."""
    out = git(root, "ls-files", "-co", "--exclude-standard", "-z", timeout=10.0)
    if out is not None:
        deleted = set((git(root, "ls-files", "-d", "-z") or "").split("\0"))  # gone, but not committed yet
        return [p for p in out.split("\0") if p and p not in deleted]
    found: List[str] = []
    skip = {".git", "node_modules", ".venv", "venv", "__pycache__"}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip]
        base = Path(dirpath).relative_to(root)
        found.extend((base / name).as_posix() for name in filenames)
        if len(found) > 20000:
            break
    return found


def person(root: Path) -> str:
    """The person at the keyboard: git user.name, else the login name. Never an email."""
    name = (git(root, "config", "user.name") or "").strip()
    if name:
        return name
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - any failure just means we don't know
        return "someone"


def today() -> str:
    """Today as YYYY-MM-DD. NSIT_TODAY overrides it, for tests."""
    return os.environ.get("NSIT_TODAY") or _dt.date.today().isoformat()


def data_dir() -> Path:
    """The plugin's per-user folder, outside the repo."""
    base = os.environ.get("CLAUDE_PLUGIN_DATA")
    path = Path(base) if base else Path(tempfile.gettempdir()) / "never-say-it-twice"
    path.mkdir(parents=True, exist_ok=True)
    return path


def relpath(root: Path, path: Path) -> str:
    """path relative to root, POSIX style; unchanged if it lies outside root."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def project_path(root: Path, path: str, cwd: Optional[str] = None) -> Optional[str]:
    """A path as the project-relative POSIX path, or None if it is outside the project."""
    if not path:
        return None
    p = Path(os.path.expanduser(path))
    if not p.is_absolute():
        p = Path(cwd or root) / p
    for candidate in (Path(os.path.normpath(p)), Path(os.path.realpath(p))):
        try:
            rel = candidate.relative_to(root).as_posix()
        except ValueError:
            continue
        return "" if rel == "." else rel
    return None
