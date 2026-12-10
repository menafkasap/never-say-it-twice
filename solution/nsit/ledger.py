"""The plugin's notebook: one JSON file in the project, shared through git.

It holds the bookkeeping for every kept line (who, when, why, scope, end, check,
breaks, history), the text of rules that live only here (task and moment rules),
and the lines that were ended or replaced. It is never loaded into Claude's context.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from . import scrub
from .project import LEDGER_REL
from .textsim import slug

Entry = Dict[str, Any]


class LedgerError(Exception):
    """The ledger can't be read; nothing should be written until a person fixes it."""


class Ledger:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.path = self.root / LEDGER_REL
        self.data = self._load()

    def _load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "entries": []}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise LedgerError(
                f"{LEDGER_REL} can't be read ({exc.__class__.__name__}). "
                "Fix it (a merge conflict?) and try again; nothing was changed."
            ) from exc
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            raise LedgerError(f"{LEDGER_REL} isn't in the expected shape; nothing was changed.")
        return data

    @property
    def entries(self) -> List[Entry]:
        return self.data["entries"]

    def active(self) -> List[Entry]:
        return [e for e in self.entries if e.get("status") == "active"]

    def get(self, entry_id: str) -> Optional[Entry]:
        return next((e for e in self.entries if e.get("id") == entry_id), None)

    def new_id(self, text: str) -> str:
        """A readable id from the line's first words, made from the scrubbed line so it never
        carries a secret ("staging-db-password-secret", not the password itself)."""
        return slug(scrub.scrub(text)[0], (e.get("id", "") for e in self.entries))

    def add(self, entry: Entry) -> None:
        self.entries.append(entry)

    def save(self, env: Iterable[str] = ()) -> None:
        """Write atomically, scrubbing every string on the way out."""
        clean, _ = scrub.scrub_tree(self.data, env)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(clean, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)
        self.data = clean
