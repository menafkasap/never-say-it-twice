"""Follow hand edits: the file is what counts, so the ledger matches each kept line again.

A line edited by hand updates its ledger entry (the old text stays in history). A line
deleted by hand counts as ended.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Tuple

from . import instructions
from .instructions import Line
from .ledger import Entry, Ledger
from .project import today


def _split(line_text: str, old_text: str, old_why: str, why_shown: bool = True) -> Tuple[str, str]:
    """Split an edited 'text: why.' line back into text and why, using the old ones as a guide.
    A line that didn't show its why is all text; the why stays as it was."""
    body = line_text.strip().rstrip(".").strip()
    if not why_shown:
        return body, old_why.strip().rstrip(".")
    old_text = old_text.strip().rstrip(".;:")
    old_why = old_why.strip().rstrip(".")
    if old_why and body.endswith(": " + old_why):
        return body[: -len(old_why) - 2].strip(), old_why
    if body.startswith(old_text + ": "):
        return old_text, body[len(old_text) + 2:].strip()
    if old_why and ": " in body:
        text, why = body.split(": ", 1)
        return text.strip(), why.strip()
    return body, ""


def follow_edits(root: Path, ledger: Ledger) -> Tuple[List[str], List[str]]:
    """Returns (ids whose line was edited by hand, ids whose line was deleted by hand)."""
    cache: Dict[str, List[Line]] = {}
    edited: List[str] = []
    ended: List[str] = []
    for entry in ledger.active():
        home = str(entry.get("home") or "")
        if not home or home == "ledger":
            continue
        line = instructions.locate(root, entry, cache)
        if line is None:
            _end(entry)
            ended.append(str(entry["id"]))
            continue
        if line.raw.strip() == instructions.render(entry):
            continue
        text, why = _split(line.text, str(entry.get("text") or ""), str(entry.get("why") or ""),
                           instructions.shows_why(entry))
        if (text, why) != (str(entry.get("text") or "").rstrip(".;:"), str(entry.get("why") or "").rstrip(".")):
            entry.setdefault("history", []).append(
                {"on": today(), "event": "edited by hand", "was": entry.get("text"), "why_was": entry.get("why")})
            entry["text"], entry["why"] = text, why
            edited.append(str(entry["id"]))
    return edited, ended


def _end(entry: Entry) -> None:
    entry.update(status="ended", ended_on=today(), ended_because="its line was deleted or rewritten by hand")
    entry.setdefault("history", []).append({"on": today(), "event": "ended", "why": "line gone from its file"})
