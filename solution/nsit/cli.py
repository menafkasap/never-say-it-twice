"""nsit: never-say-it-twice from the command line.

  nsit status [--all]   what this project keeps, and where each line lives
  nsit audit [--fix]    look for secrets in everything the plugin keeps
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Dict, List

from . import audit, checks, instructions, memory
from .ledger import Entry, Ledger, LedgerError
from .lock import project_lock
from .project import RULES_REL, find_root


def _describe(entry: Entry) -> str:
    bits = [str(entry.get("kind") or "rule")]
    if entry.get("said_on"):
        bits.append(instructions.attribution(entry))
    where = entry.get("where") or {}
    if where.get("tasks"):
        bits.append("tasks: " + ", ".join(where["tasks"]))
    if where.get("before"):
        bits.append("before: " + ", ".join(where["before"]))
    if where.get("at") == "stop":
        bits.append("before finishing a turn")
    if entry.get("until"):
        bits.append("ends " + memory._until_words(entry["until"]))
    if entry.get("source") == checks.HAND:
        bits.append("written by hand")
    if entry.get("check"):
        bits.append("checked: " + checks.describe(entry["check"]))
    breaks = len(entry.get("breaks") or [])
    if breaks:
        bits.append(f"broken {breaks} time(s)")
    if entry.get("stage") == "block":
        bits.append("enforced")
    return f"  {entry.get('id')}: {entry.get('text')} ({'; '.join(bits)})"


def _heading(home: str, entries: List[Entry]) -> str:
    if home == "ledger":
        return "In the ledger, shown for their tasks, commands and moments"
    if home.startswith(RULES_REL + "/"):
        paths: List[str] = []
        for entry in entries:
            for path in (entry.get("where") or {}).get("paths") or []:
                if path not in paths:
                    paths.append(path)
        return f"{home} (for {', '.join(paths)})" if paths else home
    return home


def status(root: Path, show_all: bool) -> int:
    try:
        ledger = Ledger(root)
    except LedgerError as err:
        print(err)
        return 1
    active = ledger.active()
    if not ledger.entries:
        print("never-say-it-twice keeps nothing for this project yet.")
        return 0
    hand = sum(1 for e in active if e.get("source") == checks.HAND)
    counted = f", and counts the breaks of {hand} line(s) written by hand" if hand else ""
    print(f"never-say-it-twice keeps {len(active) - hand} line(s) for this project{counted}.")
    groups: Dict[str, List[Entry]] = {}
    for entry in active:
        groups.setdefault(str(entry.get("home") or "ledger"), []).append(entry)
    for home in sorted(groups, key=lambda h: (h == "ledger", not h.endswith("CLAUDE.md"), h)):
        print()
        print(_heading(home, groups[home]))
        for entry in groups[home]:
            print(_describe(entry))
    rest = [e for e in ledger.entries if e.get("status") != "active"]
    if rest:
        print()
        if show_all:
            print("Ended or replaced")
            for entry in rest:
                print("  " + memory.describe(entry))
        else:
            print(f"{len(rest)} line(s) ended or replaced: `nsit status --all` lists them.")
    return 0


def run_audit(root: Path, fix: bool) -> int:
    if fix:
        with project_lock(root):
            fixed = audit.fix(root)
        if fixed:
            print(f"Scrubbed {len(fixed)} line(s) the plugin keeps:")
            for finding in fixed:
                print(f"  {finding}")
    files = audit.kept_files(root)
    findings = audit.find(root)
    print(f"never-say-it-twice audit: {len(files)} file(s) looked at, {len(findings)} possible secret(s).")
    for finding in findings:
        print(f"  {finding}")
    if any(f.owned for f in findings):
        print("`nsit audit --fix` scrubs the plugin's own lines. Lines written by hand are yours to change.")
    return 1 if findings else 0


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(prog="nsit", description="never-say-it-twice: what this project keeps.")
    sub = parser.add_subparsers(dest="command", metavar="command")
    cmd = sub.add_parser("status", help="show what is kept, and where")
    cmd.add_argument("--all", action="store_true", help="also list ended and replaced lines")
    cmd = sub.add_parser("audit", help="look for secrets in everything the plugin keeps")
    cmd.add_argument("--fix", action="store_true", help="scrub the plugin's own lines in place")
    args = parser.parse_args(argv)
    if args.command == "status":
        return status(find_root(), args.all)
    if args.command == "audit":
        return run_audit(find_root(), args.fix)
    parser.print_help()
    return 2
