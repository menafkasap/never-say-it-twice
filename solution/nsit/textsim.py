"""Small text tools for comparing instruction lines: words, anchors, negation, similarity, ids."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import FrozenSet, Iterable

_STOP = set("""
a an the to of in on for and or but is are was were be been being it its this that these those
with as at by from into onto we our us you your i me my they them their he she his her so if then
than there here do does did done will would can could should shall may might must also just very
really please only all any some each every now always when while where which what who how
""".split())

# Verbs and nouns so common in instructions that sharing them says nothing about the topic.
_WEAK = set("use run make add keep get set put go need want let file code thing way instead rather".split())

_SLUG_STOP = set("a an the to of in on for and or is are be it this that with as at by from we our you your".split())

_NEGATION = re.compile(
    r"(?i)\b(?:never|not|no|don'?t|doesn'?t|isn'?t|aren'?t|won'?t|shouldn'?t|mustn'?t|can'?t|cannot|avoid|stop)\b")
_BACKTICK = re.compile(r"`([^`]+)`")
_PATHLIKE = re.compile(
    r"(?<![\w@`])(?:\.{1,2}/)?[\w.@-]+(?:/[\w.*@{},-]+)+/?"
    r"|(?<![\w/`])[\w-]+\.(?:md|json|ya?ml|toml|ts|tsx|js|jsx|mjs|cjs|py|rb|go|rs|java|kt|swift|php|cs|sh|"
    r"sql|css|scss|html|lock|env|txt|cfg|ini)\b")
_ATTRIBUTION = re.compile(r"\s*\([^()]*\d{4}-\d{2}-\d{2}[^()]*\)\s*(?:\[enforced\])?\s*$")
_MARKER = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?")
_WORD = re.compile(r"[a-z][a-z0-9]*")


def body(line: str) -> str:
    """A line without its list marker (and checkbox)."""
    return _MARKER.sub("", line, count=1).strip()


def strip_attribution(text: str) -> str:
    """Drop a trailing '(who, 2026-12-10)' and '[enforced]'."""
    return _ATTRIBUTION.sub("", text).strip()


def normalize(text: str) -> str:
    """Lowercase words only, for exact comparisons."""
    return " ".join(re.findall(r"[a-z0-9]+", text.lower().replace("`", "")))


def negated(text: str) -> bool:
    return bool(_NEGATION.search(text))


def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "s"):
        if word.endswith(suffix) and len(word) > len(suffix) + 2 and not word.endswith("ss"):
            return word[: -len(suffix)]
    return word


@lru_cache(maxsize=4096)  # comparing every pair of lines asks for the same line's words again and again
def stems(text: str, code: bool = True) -> FrozenSet[str]:
    """Content words, roughly stemmed, without stop words and negations.

    With code=False, words inside backticks are left out: they are compared as anchors."""
    if not code:
        text = _BACKTICK.sub(" ", text)
    plain = _NEGATION.sub(" ", text.lower().replace("’", "'"))
    return frozenset(_stem(w) for w in _WORD.findall(plain) if len(w) > 1 and w not in _STOP and w not in _WEAK)


def _clean_anchor(token: str, lower: bool) -> str:
    token = token.strip().strip(".,;:()[]\"'")
    if lower:
        token = token.lower()
    for tail in ("/**/*", "/**", "/*", "**", "/"):
        if token.endswith(tail) and len(token) > len(tail):
            token = token[: -len(tail)]
    return token


@lru_cache(maxsize=4096)
def anchors(text: str, lower: bool = True) -> FrozenSet[str]:
    """Things a line points at: backticked spans, paths and file names (lowercased for comparing)."""
    found = {_clean_anchor(m.group(1), lower) for m in _BACKTICK.finditer(text)}
    found |= {_clean_anchor(m.group(0), lower) for m in _PATHLIKE.finditer(_BACKTICK.sub(" ", text))}
    return frozenset(a for a in found if a)


def similarity(a: str, b: str, code: bool = True) -> float:
    """Dice coefficient of the two lines' stems, 0..1."""
    sa, sb = stems(a, code), stems(b, code)
    if not sa or not sb:
        return 0.0
    return 2 * len(sa & sb) / (len(sa) + len(sb))


def is_duplicate(a: str, b: str) -> bool:
    """Same rule said twice: same words (roughly), same polarity, same things pointed at."""
    if normalize(a) == normalize(b):
        return True
    if negated(a) != negated(b):
        return False
    aa, ab = anchors(a), anchors(b)
    if aa and ab and aa.isdisjoint(ab):
        return False
    return similarity(a, b) >= 0.85


def is_related(a: str, b: str) -> bool:
    """Lines that may be about the same thing, so a new one might replace the old one."""
    return similarity(a, b, code=False) >= 0.5 or bool(anchors(a) & anchors(b))


def slug(text: str, taken: Iterable[str] = ()) -> str:
    """A short, readable, unique id like 'pnpm-never-npm'."""
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower().replace("`", "")) if w not in _SLUG_STOP]
    base = "-".join(words[:4])[:40].strip("-") or "rule"
    taken = set(taken)
    candidate, n = base, 2
    while candidate in taken:
        candidate = f"{base}-{n}"
        n += 1
    return candidate
