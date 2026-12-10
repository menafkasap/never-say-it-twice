"""Keep secrets out of everything the plugin writes.

Every string the plugin stores passes through scrub(). It removes known token
formats, secret-looking assignments, passwords in URLs, long random strings, and
any value found in the project's .env files. Those .env values are read into
memory when needed and never written anywhere.
"""

from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Any, Iterable, List, Set, Tuple

REDACTED = "[secret removed]"

# Known token formats: the families the repo's ./check looks for, plus a few common ones.
_KNOWN = [
    ("a private key", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----)?")),
    ("an API key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}")),
    ("a GitHub token", re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{30,}")),
    ("a GitHub token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}")),
    ("an npm token", re.compile(r"\bnpm_[A-Za-z0-9]{30,}")),
    ("an AWS key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("a Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("a Stripe key", re.compile(r"\b[spr]k_(?:live|test)_[0-9A-Za-z]{16,}")),
    ("a JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("a bearer token", re.compile(r"(?i)(?<=bearer\s)[A-Za-z0-9._~+/=-]{16,}")),
]

# A password inside a URL (the part between "user:" and "@host"): only the password is removed.
_URL_CREDS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@]+:)([^/\s@]+)(@)")

_SECRET_NAME = (
    r"(?:secret|token|passw(?:or)?d|passwd|pwd|api[_-]?key|apikey|access[_-]?key|"
    r"private[_-]?key|client[_-]?secret|auth[_-]?token|credential|signature|salt|session[_-]?key)"
)
# NAME=value or NAME: value where NAME looks secret. Only the value is removed.
_ASSIGN = re.compile(
    r"(?i)\b([A-Za-z0-9_.-]*" + _SECRET_NAME + r"[A-Za-z0-9_.-]*)(\s*[:=]\s*)([\"']?)([^\s\"'`,;)]{6,})"
)
_PLACEHOLDER = re.compile(r"^(?:[$<{%].*|[xX*.]+|changeme|example|placeholder|redacted|true|false|null|none)$",
                          re.IGNORECASE)

# Long runs of token characters. No '/' or '.', so paths and dotted names never qualify,
# and '=' only as base64 padding, so NAME=value splits into a name and a value.
_CANDIDATE = re.compile(r"[A-Za-z0-9_+-]{24,}={0,2}")

_ENV_FILE = re.compile(r"^\.env(?:rc|\..+)?$")  # .env, .env.local, .env.production, .envrc
_ENV_EXAMPLE = re.compile(r"\.(?:example|sample|template|dist|defaults?)$", re.IGNORECASE)
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(.*?)\s*$")
_SECRETISH_ENV_NAME = re.compile(
    r"(?i)(secret|token|pass|pwd|key|auth|credential|private|signature|salt|dsn|cookie|session|cert)")
# Config words that are never secret: hiding them would blank ordinary words in every line kept.
_COMMON_VALUES = {
    "true", "false", "yes", "no", "on", "off", "null", "none", "nil", "undefined", "empty",
    "localhost", "development", "production", "staging", "test", "testing", "local", "dev", "prod",
    "debug", "info", "warn", "warning", "error", "trace",
    "file", "files", "sync", "async", "redis", "mysql", "postgres", "postgresql", "sqlite", "memory",
    "database", "array", "cookie", "smtp", "log", "public", "private", "lax", "strict", "single",
    "stack", "daily", "http", "https", "utf8", "utf-8",
}
_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next",
              "target", "vendor", ".claude"}


def _entropy(text: str) -> float:
    counts = {c: text.count(c) for c in set(text)}
    n = len(text)
    return -sum((k / n) * math.log2(k / n) for k in counts.values())


def _looks_random(token: str) -> bool:
    if re.fullmatch(r"[0-9a-fA-F]{32,}", token):
        return True
    if token.count("_") + token.count("-") >= 3:  # words_joined_like_this, version-1-2-3
        return False
    digits = sum(c.isdigit() for c in token)
    letters = sum(c.isalpha() for c in token)
    if digits < 4 or letters < 4 or digits / len(token) < 0.12:
        return False
    return _entropy(token) >= 3.5


def _env_value(raw: str) -> str:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] in "\"'" and raw.endswith(raw[0]):
        return raw[1:-1]
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def _worth_hiding(name: str, value: str) -> bool:
    if len(value) < 4 or value.lower() in _COMMON_VALUES:
        return False
    if _SECRETISH_ENV_NAME.search(name):
        return True  # even a short or numeric password
    if re.fullmatch(r"[\d.:]+", value):  # ports, versions, addresses
        return False
    return len(value) >= 8 and not re.fullmatch(r"[a-z]+", value)


def env_values(root: Path, max_depth: int = 3) -> Set[str]:
    """Values from the project's .env files (not .env.example and friends) that count as secret."""
    values: Set[str] = set()
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        dirnames[:] = [] if depth >= max_depth else [d for d in dirnames if d not in _SKIP_DIRS]
        for name in filenames:
            if not _ENV_FILE.match(name) or _ENV_EXAMPLE.search(name):
                continue
            try:
                lines = (Path(dirpath) / name).read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in lines:
                match = _ENV_LINE.match(line)
                if not match or line.lstrip().startswith("#"):
                    continue
                value = _env_value(match.group(2))
                if _worth_hiding(match.group(1), value):
                    values.add(value)
    return values


def _occurrences(text: str, value: str) -> Iterable[int]:
    start = text.find(value)
    while start != -1:
        before = text[start - 1] if start > 0 else ""
        after = text[start + len(value)] if start + len(value) < len(text) else ""
        edge_ok = not (value[0].isalnum() and before.isalnum()) and not (value[-1].isalnum() and after.isalnum())
        if edge_ok:
            yield start
        start = text.find(value, start + 1)


def _merge(spans: List[Tuple[int, int, str]]) -> List[Tuple[int, int, str]]:
    merged: List[Tuple[int, int, str]] = []
    for start, end, kind in sorted(spans):
        if merged and start <= merged[-1][1]:
            last = merged[-1]
            merged[-1] = (last[0], max(last[1], end), last[2])
        else:
            merged.append((start, end, kind))
    return merged


def find(text: str, env: Iterable[str] = ()) -> List[Tuple[int, int, str]]:
    """Spans of text that hold a secret, as (start, end, what it looks like)."""
    if not text:
        return []
    spans: List[Tuple[int, int, str]] = []
    for kind, pattern in _KNOWN:
        spans.extend((m.start(), m.end(), kind) for m in pattern.finditer(text))
    spans.extend((m.start(2), m.end(2), "a password in a URL") for m in _URL_CREDS.finditer(text))
    for m in _ASSIGN.finditer(text):
        if not _PLACEHOLDER.match(m.group(4)):
            spans.append((m.start(4), m.end(4), "a secret value"))
    spans.extend((m.start(), m.end(), "a random-looking token")
                 for m in _CANDIDATE.finditer(text) if _looks_random(m.group(0)))
    for value in env:
        spans.extend((s, s + len(value), "a value from .env") for s in _occurrences(text, value))
    return _merge(spans)


def scrub(text: str, env: Iterable[str] = ()) -> Tuple[str, List[str]]:
    """Return text with every secret replaced by REDACTED, and what was found."""
    spans = find(text, env)
    if not spans:
        return text, []
    pieces: List[str] = []
    kinds: List[str] = []
    last = 0
    for start, end, kind in spans:
        pieces.append(text[last:start])
        pieces.append(REDACTED)
        last = end
        if kind not in kinds:
            kinds.append(kind)
    pieces.append(text[last:])
    return "".join(pieces), kinds


def mostly_secret(text: str, env: Iterable[str] = ()) -> bool:
    """True when a line holds a secret and too little is left without it to be worth keeping."""
    clean, kinds = scrub(text, env)
    if not kinds:
        return False
    rest = re.findall(r"[A-Za-z]{2,}", clean.replace(REDACTED, " "))
    return len(rest) < 3


def scrub_tree(value: Any, env: Iterable[str] = ()) -> Tuple[Any, List[str]]:
    """scrub() every string inside dicts and lists."""
    env = list(env)
    found: List[str] = []

    def walk(item: Any) -> Any:
        if isinstance(item, str):
            clean, kinds = scrub(item, env)
            found.extend(k for k in kinds if k not in found)
            return clean
        if isinstance(item, dict):
            return {key: walk(val) for key, val in item.items()}
        if isinstance(item, list):
            return [walk(val) for val in item]
        return item

    return walk(value), found
