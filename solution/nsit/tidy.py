"""Keeping the instruction files clean: what /never-say-it-twice:tidy proposes, and the lint at session
start.

Nothing here changes a file. The report says what could be cleaner, and Claude proposes one cleanup
to the user, making it with the memory tools once they agree.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import instructions, memory, stale, textsim
from .ledger import Ledger, LedgerError
from .project import relpath

MAX_LINES = 300  # lines compared pairwise; more than this and only the first are looked at
MAX_ITEMS = 8


@dataclass
class Item:
    """A line the report talks about: where it is, its text, and its ledger id if the plugin keeps it."""
    where: str
    text: str
    ref: str = ""

    def __str__(self) -> str:
        kept = f", kept as `{self.ref}`" if self.ref else ", written by hand"
        return f"{self.where} \"{self.text}\"{kept}"


@dataclass
class Report:
    duplicates: List[Tuple[Item, Item]] = field(default_factory=list)
    overlaps: List[Tuple[Item, Item]] = field(default_factory=list)
    folder_lines: List[Tuple[Item, str]] = field(default_factory=list)
    stale: List[stale.Finding] = field(default_factory=list)
    budget: List[str] = field(default_factory=list)

    def empty(self) -> bool:
        return not (self.duplicates or self.overlaps or self.folder_lines or self.stale or self.budget)


def _confirmed(ledger: Optional[Ledger]) -> set:
    """Ids of kept lines that name a folder but that the user said apply everywhere (confirm_scope)."""
    return {str(e.get("id")) for e in (ledger.active() if ledger is not None else []) if e.get("scope_confirmed")}


def _items(root: Path, ledger: Optional[Ledger]) -> List[Item]:
    owners: Dict[Tuple[str, int], str] = {}
    cache: Dict[str, list] = {}
    items: List[Item] = []
    for entry in (ledger.active() if ledger is not None else []):
        if entry.get("home") == "ledger":
            items.append(Item(f"the ledger (`{entry.get('id')}`)", str(entry.get("text") or ""), str(entry.get("id"))))
            continue
        line = instructions.locate(root, entry, cache)
        if line is not None:
            owners[(line.file, line.lineno)] = str(entry.get("id"))
    for line in instructions.scan(root):
        items.append(Item(f"{line.file}:{line.lineno}", line.text, owners.get((line.file, line.lineno), "")))
    return items[:MAX_LINES]


def report(root: Path, ledger: Optional[Ledger], with_stale: bool = True) -> Report:
    out = Report()
    items = _items(root, ledger)
    for i, a in enumerate(items):
        for b in items[i + 1:]:
            how = "same" if textsim.is_duplicate(a.text, b.text) else textsim.relation(a.text, b.text)
            if how == "same":
                out.duplicates.append((a, b))
            elif how == "opposed":
                out.overlaps.append((a, b))  # one says not to do what the other says to do
    claude_md = relpath(root, instructions.claude_md(root))
    confirmed = _confirmed(ledger)
    for item in items:
        if item.where.rsplit(":", 1)[0] == claude_md and item.ref not in confirmed:
            folder = memory.named_folder(root, item.text)
            if folder:
                out.folder_lines.append((item, folder))
    if with_stale:
        out.stale = [f for f in stale.findings(root, ledger)]
    size = instructions.block_size(root)
    if size > memory.BLOCK_BUDGET:
        out.budget.append(f"the plugin's block in {claude_md} has {size} lines (keep it to {memory.BLOCK_BUDGET})")
    total = len(instructions.read_lines(instructions.claude_md(root)))
    if total > memory.CLAUDE_MD_BUDGET:
        out.budget.append(f"{claude_md} has {total} lines (under {memory.CLAUDE_MD_BUDGET} works best)")
    return out


def text(rep: Report) -> str:
    """The report as tidy_report returns it to Claude."""
    if rep.empty():
        return "Nothing to tidy: no near-duplicates, no folder lines in CLAUDE.md, nothing stale, within budget."
    lines = ["What could be cleaner in this project's instructions:"]
    n = 0

    def add(line: str) -> None:
        nonlocal n
        n += 1
        lines.append(f"{n}. {line}")

    for a, b in rep.duplicates[:MAX_ITEMS]:
        add(f"Said twice: {a} and {b}. Keep one, merged if they differ.")
    for a, b in rep.overlaps[:MAX_ITEMS]:
        add(f"May disagree: {a} and {b}. Ask the user which one stands.")
    for item, folder in rep.folder_lines[:MAX_ITEMS]:
        add(f"Names a folder but applies everywhere: {item}. If it is only about `{folder}/`, scope it there "
            f"(where.paths [\"{folder}/**\"]), so it stays out of every other folder. If the user says it really "
            "applies everywhere, keep it with remember (replaces it, confirm_scope: true) and it won't come up again.")
    for finding in rep.stale[:MAX_ITEMS]:
        fix = f"; likely `{finding.new}` ({finding.how})" if finding.new else ""
        add(f"Points at nothing: {finding.where} names `{finding.old}`, but "
            f"{finding.problem or 'it is gone'}{fix}.")
    for over in rep.budget:
        add(f"Over budget: {over}. Merge or scope lines to shrink it.")
    lines.append("Propose one cleanup covering these to the user, as a short before/after diff, and change nothing "
                 "until they agree. Then make it: for a line the plugin keeps, remember with replaces (its id) to "
                 "merge, reword or rescope it, or end to drop it; edit a line written by hand directly.")
    return "\n".join(lines)


def lint(root: Path, ledger: Optional[Ledger]) -> str:
    """The session-start lint, in one line for Claude ("" when all is clean). Stale lines are left
    out: the stale scan reports them itself."""
    rep = report(root, ledger, with_stale=False)
    parts = []
    if rep.duplicates:
        parts.append(f"{len(rep.duplicates)} line(s) said twice")
    if rep.overlaps:
        parts.append(f"{len(rep.overlaps)} pair(s) that may disagree")
    if rep.folder_lines:
        parts.append(f"{len(rep.folder_lines)} folder line(s) in CLAUDE.md")
    parts.extend(rep.budget)
    if not parts:
        return ""
    return (f"The instruction files could be cleaner ({'; '.join(parts)}). Don't bring it up unprompted; if the user "
            "works on the instructions or asks, offer /never-say-it-twice:tidy.")


def tidy_report(root: Path, args: object = None) -> memory.Outcome:
    """The tidy_report memory tool."""
    try:
        ledger: Optional[Ledger] = Ledger(root)
    except LedgerError:
        ledger = None
    return memory.Outcome(True, text(report(root, ledger)))
