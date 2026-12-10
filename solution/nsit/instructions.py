"""Reading and writing the instruction files Claude Code loads: CLAUDE.md and .claude/rules/*.md.

Lines that apply everywhere go in a marked block at the end of CLAUDE.md. Lines for one
folder go in .claude/rules/<scope>.md under `paths:`, which Claude Code loads only when
Claude touches a matching file. Both markers are HTML comments, which Claude Code strips
before Claude sees the file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import textsim
from .project import RULES_REL, relpath

BLOCK_START = "<!-- never-say-it-twice: kept by the plugin. Edit freely; it follows your edits. -->"
BLOCK_END = "<!-- /never-say-it-twice -->"
RULES_MARK = "<!-- never-say-it-twice: rules for these paths, kept by the plugin. -->"
SECTION_AGREED = "## Agreed in this project"
SECTION_LESSONS = "## How this project really works"

Entry = Dict[str, object]


@dataclass
class Line:
    """One instruction line in a file."""

    file: str      # path relative to the project root
    lineno: int    # 1-based
    raw: str
    text: str      # without list marker or attribution
    managed: bool  # inside the plugin's CLAUDE.md block or a rules file the plugin made


# ---------------------------------------------------------------- rendering

def attribution(entry: Entry) -> str:
    date = str(entry.get("said_on") or "")
    if entry.get("kind") == "lesson":
        return f"learned {date}".strip()
    said = str(entry.get("said_by") or "")
    noted = str(entry.get("noted_by") or "")
    who = said if (not noted or said == noted) else f"{said} via {noted}"
    return f"{who}, {date}" if who else date


# The text gives a reason of its own: "...: it rewrites this page", "... because ...".
_OWN_REASON = re.compile(
    r"(?i)\b(?:because|since|so that|otherwise)\b"
    r"|:\s+(?:it|its|it's|they|they're|this|that|these|those|the|we|our|otherwise|else|or)\b")


def shows_why(entry: Entry) -> bool:
    """Is the why written out in the line? Not when the text already says it or gives a reason of
    its own: the line would say it twice. The why stays in the ledger either way."""
    text = str(entry.get("text") or "")
    why = str(entry.get("why") or "").strip()
    if not why:
        return False
    plain = re.sub(r"`[^`]*`", "x", text)  # a colon inside code says nothing
    own = _OWN_REASON.search(plain)
    if own and len(plain[: own.start()].split()) >= 3:
        return False
    wanted = textsim.stems(why)
    return not wanted or len(wanted & textsim.stems(text)) < 0.75 * len(wanted)


def render(entry: Entry) -> str:
    """The line as it appears in an instruction file."""
    text = str(entry.get("text") or "").strip().rstrip(".;:")
    why = str(entry.get("why") or "").strip().rstrip(".")
    line = f"- {text}: {why}." if why and shows_why(entry) else f"- {text}."
    line += f" ({attribution(entry)})"
    if entry.get("stage") == "block":
        line += " [enforced]"
    return line


def section_for(kind: object) -> str:
    return SECTION_LESSONS if kind == "lesson" else SECTION_AGREED


# ---------------------------------------------------------------- files

def read_lines(path: Path) -> List[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def write_lines(path: Path, lines: List[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")


def claude_md(root: Path) -> Path:
    """The CLAUDE.md the plugin writes to: ./CLAUDE.md, else ./.claude/CLAUDE.md, else a new ./CLAUDE.md."""
    for candidate in (root / "CLAUDE.md", root / ".claude" / "CLAUDE.md"):
        if candidate.exists():
            return candidate
    return root / "CLAUDE.md"


def instruction_files(root: Path) -> List[Path]:
    files = [p for p in (root / "CLAUDE.md", root / ".claude" / "CLAUDE.md") if p.is_file()]
    rules = root / RULES_REL
    if rules.is_dir():
        files.extend(sorted(p for p in rules.rglob("*.md") if p.is_file()))
    return files


def _block(lines: List[str]) -> Optional[Tuple[int, int]]:
    """(start, end) line indexes of the plugin's CLAUDE.md block; end may be len(lines) if unclosed."""
    start = next((i for i, l in enumerate(lines) if l.strip().startswith("<!-- never-say-it-twice: kept")), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].strip() == BLOCK_END), len(lines))
    return start, end


def frontmatter_paths(lines: List[str]) -> Tuple[Optional[List[str]], int]:
    """A rules file's `paths:` and the index of its first body line."""
    if not lines or lines[0].strip() != "---":
        return None, 0
    close = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if close is None:
        return None, 0
    paths: List[str] = []
    in_list = False
    for line in lines[1:close]:
        head = re.match(r"^paths\s*:\s*(.*)$", line)
        if head:
            rest = head.group(1).strip()
            in_list = not rest
            if rest:
                paths.extend(p.strip().strip("'\"") for p in rest.strip("[]").split(",") if p.strip())
            continue
        item = re.match(r"^\s*-\s*(.+)$", line)
        if in_list and item:
            paths.append(item.group(1).strip().strip("'\""))
        elif line.strip():
            in_list = False
    return paths, close + 1


def _is_plugin_rules_file(lines: List[str], body_start: int) -> bool:
    return any(l.strip() == RULES_MARK for l in lines[body_start:body_start + 2])


# ---------------------------------------------------------------- scanning

def scan_file(root: Path, path: Path) -> List[Line]:
    """Instruction-like lines of one file: list items and sentences, outside code, comments and headings."""
    lines = read_lines(path)
    rel = relpath(root, path)
    body_start = 0
    plugin_file = False
    if rel.startswith(RULES_REL + "/"):
        _, body_start = frontmatter_paths(lines)
        plugin_file = _is_plugin_rules_file(lines, body_start)
    block = _block(lines)
    found: List[Line] = []
    in_code = in_comment = False
    for i in range(body_start, len(lines)):
        raw = lines[i]
        s = raw.strip()
        if s.startswith("```") or s.startswith("~~~"):
            in_code = not in_code
            continue
        if in_code:
            continue
        if in_comment:
            in_comment = "-->" not in s
            continue
        if s.startswith("<!--"):
            in_comment = "-->" not in s
            continue
        if not s or s.startswith(("#", "@", "|", "---")):
            continue
        text = textsim.strip_attribution(textsim.body(s))
        if len(text.split()) < 3:
            continue
        managed = plugin_file or (block is not None and block[0] < i < block[1])
        found.append(Line(rel, i + 1, raw, text, managed))
    return found


def scan(root: Path) -> List[Line]:
    found: List[Line] = []
    for path in instruction_files(root):
        found.extend(scan_file(root, path))
    return found


def locate(root: Path, entry: Entry, cache: Optional[Dict[str, List[Line]]] = None) -> Optional[Line]:
    """Find a kept entry's line in its home file, following hand edits where it can."""
    home = str(entry.get("home") or "")
    if not home or home == "ledger" or not (root / home).is_file():
        return None
    if cache is not None and home in cache:
        lines = cache[home]
    else:
        lines = scan_file(root, root / home)
        if cache is not None:
            cache[home] = lines
    rendered = render(entry)
    for line in lines:
        if line.raw.strip() == rendered:
            return line
    want = textsim.normalize(str(entry.get("text") or ""))
    for line in lines:
        if want and textsim.normalize(line.text).startswith(want):
            return line
    full = f"{entry.get('text', '')} {entry.get('why', '')}"
    best, score = None, 0.0
    for line in lines:
        s = textsim.similarity(line.text, full)
        if s > score:
            best, score = line, s
    return best if score >= 0.75 else None


# ---------------------------------------------------------------- writing

def add_global(root: Path, entry: Entry) -> Tuple[str, int]:
    """Add a line to the plugin's block in CLAUDE.md. Returns (file, line number)."""
    path = claude_md(root)
    lines = read_lines(path)
    if not path.exists() and (root / "AGENTS.md").exists():
        lines = ["@AGENTS.md", ""]  # creating CLAUDE.md would otherwise stop AGENTS.md from loading
    block = _block(lines)
    if block is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [BLOCK_START, BLOCK_END]
        block = (len(lines) - 2, len(lines) - 1)
    elif block[1] == len(lines):
        lines.append(BLOCK_END)
    start, end = block
    heading = section_for(entry.get("kind"))
    rendered = render(entry)
    at = next((i for i in range(start + 1, end) if lines[i].strip() == heading), None)
    if at is None:
        insert = end
        if heading == SECTION_AGREED:
            lessons = next((i for i in range(start + 1, end) if lines[i].strip() == SECTION_LESSONS), None)
            insert = lessons if lessons is not None else end
        new = [heading, rendered]
        if insert - 1 > start and lines[insert - 1].strip():
            new.insert(0, "")
        if insert < end:
            new.append("")
        lines[insert:insert] = new
        lineno = insert + new.index(rendered) + 1
    else:
        stop = at + 1
        while stop < end and not lines[stop].startswith("## "):
            stop += 1
        while stop - 1 > at and not lines[stop - 1].strip():
            stop -= 1
        lines.insert(stop, rendered)
        lineno = stop + 1
    write_lines(path, lines)
    return relpath(root, path), lineno


def _scope_name(paths: List[str]) -> str:
    """A file name from the first path: 'src/legacy/**' -> 'src-legacy', 'src/**/*.{ts,tsx}' -> 'src-ts-tsx'."""
    name = re.sub(r"[^A-Za-z0-9]+", "-", re.sub(r"[*?{}\[\]]", "", paths[0])).strip("-").lower()
    return name[:48].strip("-") or "scoped"


def rules_file_for(root: Path, paths: List[str]) -> Path:
    """The plugin's rules file for exactly these paths, or a new file name for them."""
    folder = root / RULES_REL
    want = sorted(paths)
    if folder.is_dir():
        for path in sorted(folder.rglob("*.md")):
            lines = read_lines(path)
            found, body_start = frontmatter_paths(lines)
            if found is not None and sorted(found) == want and _is_plugin_rules_file(lines, body_start):
                return path
    base = _scope_name(paths)
    path, n = folder / f"{base}.md", 2
    while path.exists():
        path, n = folder / f"{base}-{n}.md", n + 1
    return path


def add_scoped(root: Path, entry: Entry) -> Tuple[str, int]:
    """Add a line to the rules file for the entry's paths. Returns (file, line number)."""
    paths = list(entry["where"]["paths"])  # type: ignore[index]
    path = rules_file_for(root, paths)
    rendered = render(entry)
    if path.exists():
        lines = read_lines(path)
        stop = len(lines)
        while stop > 0 and not lines[stop - 1].strip():
            stop -= 1
        lines.insert(stop, rendered)
        lineno = stop + 1
    else:
        lines = ["---", "paths:"] + [f'  - "{p}"' for p in paths] + ["---", RULES_MARK, rendered]
        lineno = len(lines)
    write_lines(path, lines)
    return relpath(root, path), lineno


def replace_at(root: Path, file: str, lineno: int, rendered: str) -> None:
    """Put a rendered line in place of line `lineno`, keeping that line's indent and list marker."""
    path = root / file
    lines = read_lines(path)
    old = lines[lineno - 1]
    marker = re.match(r"^(\s*)([-*+]|\d+[.)])\s+", old)
    content = rendered[2:] if rendered.startswith("- ") else rendered
    lines[lineno - 1] = (marker.group(1) + marker.group(2) + " " + content) if marker else (
        re.match(r"^\s*", old).group(0) + content)
    write_lines(path, lines)


def remove_at(root: Path, file: str, lineno: int) -> None:
    """Remove line `lineno`, then tidy up: an emptied section, block or plugin rules file goes too."""
    path = root / file
    lines = read_lines(path)
    del lines[lineno - 1]
    if file.startswith(RULES_REL + "/"):
        _, body_start = frontmatter_paths(lines)
        if _is_plugin_rules_file(lines, body_start) and not any(
                l.strip() and l.strip() != RULES_MARK for l in lines[body_start:]):
            path.unlink()
            return
    lines = _tidy_block(lines)
    if not any(l.strip() for l in lines):
        path.unlink()
        return
    write_lines(path, lines)


def _tidy_block(lines: List[str]) -> List[str]:
    block = _block(lines)
    if block is None:
        return lines
    start, end = block
    inner = lines[start + 1:end]
    kept: List[str] = []
    i = 0
    while i < len(inner):
        line = inner[i]
        if line.startswith("## "):
            j = i + 1
            while j < len(inner) and not inner[j].startswith("## "):
                j += 1
            if any(l.strip() for l in inner[i + 1:j]):
                kept.extend(inner[i:j])
            i = j
            continue
        kept.append(line)
        i += 1
    while kept and not kept[-1].strip():
        kept.pop()
    while kept and not kept[0].strip():
        kept.pop(0)
    if not any(l.strip() for l in kept):
        before = lines[:start]
        while before and not before[-1].strip():
            before.pop()
        return before + lines[end + 1:]
    return lines[:start + 1] + kept + lines[end:]


def block_size(root: Path) -> int:
    """How many lines the plugin's CLAUDE.md block holds."""
    lines = read_lines(claude_md(root))
    block = _block(lines)
    if block is None:
        return 0
    return sum(1 for l in lines[block[0] + 1:block[1]] if l.strip().startswith("- "))
