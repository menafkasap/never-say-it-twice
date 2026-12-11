"""When is a prompt worth a nudge? Cheap word checks only: Claude decides what, if anything, to keep.

Only the names of the signals that matched are ever stored, never the prompt.
"""

from __future__ import annotations

import re
from typing import Dict, List, Pattern


def _rx(pattern: str) -> Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


# The start of a sentence, or of what follows "please", "ok" and the like.
_START = r"(?:^|[.!?;:\n]\s*|\b(?:please|also|and|but|just|so|now|ok|okay)\s+)"
_NOT_A_KEEP = r"(?!\s+(?:to|when|how|why|what|where|which|who|whether|if)\b)"  # "remember to ...", "remember when"

# One of these is enough for the nudge.
STRONG: Dict[str, Pattern[str]] = {
    "from now on": _rx(r"\bfrom now on\b|\bgoing forward\b|\bfrom here on\b|" + _START + r"next time\b"
                       r"|\bfor next time\b"),
    "always": _rx(r"\balways\b"),
    "never": _rx(r"\bnever\b(?!\s*mind)"),
    "until": _rx(r"\buntil\b|\btill\b"),
    "remember": _rx(r"\bremember\b|\bkeep in mind\b|\bdon'?t forget\b|\bnote that\b"),
    "decided": _rx(r"\b(?:we|i|they|team)(?:'ve|'d|\s+have|\s+had)?(?:\s+(?:just|already|finally))?\s+"
                   r"(?:decided|agreed|settled on)\b|\bagreed\b"),
    "correction": _rx(r"^\s*(?:no|nope|wrong)\b[,.!:;\u2014\u2013-]|\bthat'?s (?:wrong|not (?:right|how|what))\b"
                      r"|\bwe don'?t do (?:it|that|things)\b|\b(?:i|we)(?:'ve|\s+have)?(?:\s+already)?\s+told you\b"
                      r"|\bhow many times (?:do|must|have) i\b|\b(?:don'?t|do not|never) do that again\b"),
}

# Only these send Claude back at the end of a turn in which nothing was kept (job 1's safety net). Each is
# a stricter form of the strong signal of the same name: one that says outright that something should
# outlast the task. "Always", "never", "until", a bare "No," or "Remember to" also turn up in plain bug
# reports and requests ("the cart always shows the wrong total"), so they only get the nudge.
CLEAR: Dict[str, Pattern[str]] = {
    "from now on": STRONG["from now on"],
    "remember": _rx(_START + r"remember\b" + _NOT_A_KEEP + r"|\b(?:can|could|will|would) you (?:please )?remember\b"
                    + _NOT_A_KEEP),
    "decided": _rx(r"\b(?:we|i|they|team)(?:'ve|'d|\s+have|\s+had)?(?:\s+(?:just|already|finally))?\s+"
                   r"(?:decided|agreed|settled on)\b|\bit (?:was|has been|'s been) decided\b"),
    "correction": _rx(r"\bthat'?s not (?:how|what) we\b|\bwe don'?t do (?:it|that|things)\b"
                      r"|\b(?:i|we)(?:'ve|\s+have)?(?:\s+already)?\s+told you\b|\bhow many times (?:do|must|have) i\b"
                      r"|\b(?:don'?t|do not|never) do that again\b"
                      r"|^\s*(?:no|nope|wrong)\b[,.!:;\u2014\u2013-]\s*(?:always|never(?!\s*mind)|we (?:always|never|use|"
                      r"prefer|don'?t use|do not use))\b"),
}

# Two of these together are enough.
WEAK: Dict[str, Pattern[str]] = {
    "let's use": _rx(r"\blet'?s (?:use|go with|stick with|switch to|keep)\b"),
    "don't": _rx(r"\bdon'?t\b|\bdo not\b|\bavoid\b"),
    "for now": _rx(r"\bfor now\b|\bfor the time being\b|\btemporar(?:y|ily)\b|\bthis week\b"),
    "because": _rx(r"\bbecause\b|\bso that\b"),
    "btw": _rx(r"\bbtw\b|\bby the way\b|\bfyi\b|\bheads up\b"),
    "instead of": _rx(r"\binstead of\b|\brather than\b"),
    "prefer": _rx(r"\bprefer\b|\bconvention\b|\bpolicy\b|\brule\b"),
    "should": _rx(r"\b(?:we|you) (?:should|must|need to|have to)\b|\bmake sure\b"),
    "moved": _rx(r"\b(?:moved|switched|migrated) (?:to|from|off)\b|\bno longer\b|\banymore\b"),
}

NUDGE = ("never-say-it-twice: this message may hold something to keep (a decision, rule, correction or "
         "constraint that should outlast this task). If it does, keep it with the `remember` memory tool "
         "before you carry on. If not, ignore this.")

_CODE = re.compile(r"```.*?(?:```|\Z)|`[^`\n]*`", re.DOTALL)


def signals(prompt: str) -> List[str]:
    """Names of the signals in the prompt, strong ones first. Code is left out. A clear signal is always
    a strong one too, so the safety net never fires without the nudge."""
    text = _CODE.sub(" ", prompt or "")
    found = [name for name, rx in STRONG.items() if rx.search(text) or (name in CLEAR and CLEAR[name].search(text))]
    found += [name for name, rx in WEAK.items() if rx.search(text)]
    return found


def clear(prompt: str) -> List[str]:
    """Names of the signals in the prompt that are clear enough for the safety net. Code is left out."""
    text = _CODE.sub(" ", prompt or "")
    return [name for name, rx in CLEAR.items() if rx.search(text)]


def strong(found: List[str]) -> bool:
    return any(name in STRONG for name in found)


def fires(found: List[str]) -> bool:
    return strong(found) or sum(1 for name in found if name in WEAK) >= 2
