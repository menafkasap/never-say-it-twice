"""Keep secrets out of everything the plugin writes.

Every string the plugin stores passes through scrub(). It removes:

- known token formats: API keys, GitHub and npm tokens, AWS key ids, Slack tokens and
  webhooks, Google and Stripe keys, JWTs, private key blocks, bearer and basic auth headers;
- passwords in URLs and in `curl -u user:password`, and random-looking parts of webhook URLs;
- values given to secret-looking names in code and config: DB_PASSWORD=..., "api_key": "...";
- secrets said in a sentence: "the staging password is hunter2", "API token for staging: ...",
  "log in with password hunter2", "use hunter2 as the password", "login admin:hunter2",
  "the wifi password is correct horse battery staple";
- in any line that names a secret (password, pw, login, auth, token, key...), every
  password-shaped word, wherever it stands: "admin login: root / Tr0ub4dor&3";
- long random-looking strings, base64 with '/' and '+' included;
- every value in the project's .env files. Those are read into memory when needed and never
  written anywhere.

When in doubt it removes: a word lost from a rule costs little, one kept secret costs everything.
"""

from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Any, Iterable, List, Set, Tuple

REDACTED = "[secret removed]"
Span = Tuple[int, int, str]

# ---------------------------------------------------------------- known formats

_KNOWN = [
    ("a private key", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----)?")),
    ("an API key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}")),
    ("a GitHub token", re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{30,}")),
    ("a GitHub token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}")),
    ("an npm token", re.compile(r"\bnpm_[A-Za-z0-9]{30,}")),
    ("an AWS key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("a Slack webhook", re.compile(r"(?<=hooks\.slack\.com/services/)[A-Za-z0-9/_-]{10,}")),
    ("a Discord webhook", re.compile(r"(?<=/api/webhooks/)\d+/[A-Za-z0-9_-]{20,}")),
    ("a Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("a Stripe key", re.compile(r"\b[spr]k_(?:live|test)_[0-9A-Za-z]{16,}")),
    ("a JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("a bearer token", re.compile(r"(?i)(?<=bearer\s)[A-Za-z0-9._~+/=-]{16,}")),
]
# "Authorization: Basic dXNlcjpwYXNz" holds user:password in base64. "Basic authentication" does not.
_BASIC_AUTH = re.compile(r"(?i)(?<=\bbasic\s)[A-Za-z0-9+/]{8,}={0,2}")

# ---------------------------------------------------------------- URLs and command lines

# A password inside a URL (between "user:" and "@host"), or after `curl -u user:`. Only it goes.
_URL_CREDS = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^/\s:@]+:([^/\s@]+)@")
_USER_FLAG = re.compile(r"(?<!\S)(?:-u|--user)(?:[ \t]+|=)[^\s:@/]+:([^\s@]+)")
# `mysql -u root -phunter2`: the password is glued to -p.
_MYSQL_P = re.compile(r"\bmysql(?:dump|admin)?\b[^\n]*?(?<!\S)-p([^\s-]\S{2,})")
# A webhook or bot URL, or one with a token in its query, carries its secret in the path or query.
_URL = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s\"'`<>]+")
_URL_SECRET_CUE = re.compile(r"(?i)hooks?[./]|webhook|/bot\d|[?&](?:access_)?(?:token|key|apikey|api_key|secret|sig|"
                             r"signature|auth)=|/(?:tokens?|secrets?|keys?)/")
_URL_PART = re.compile(r"[A-Za-z0-9_+-]{16,}={0,2}")

# ---------------------------------------------------------------- words

# Small words that hold a sentence together. Never a secret, never part of a passphrase.
_FUNCTION = set("""
a an the this that these those it its they them their there here
in on at to of for from by with without within into onto over under via per about after before
and or but nor if unless until while because since though although so than then
is are was were be been being am do does did has have had can could will would shall should may might must
not no never always only just also still now very too quite really
i we you he she my our your his her me us him
""".split())

# Words that follow "the password is" without being the password: "required", "stored", "the same".
_COMMON = _FUNCTION | set("""
some any all each every both either neither none one two first last next other another such same different
what which who whom whose when where why how something nothing everything anything whatever
used use see run ask check read keep store put get set call add remove avoid prefer follow look make let try
load send fetch pull push write log print copy paste commit save find open rotate refresh share ignore change
update reset cut sent kept lost known shown given taken hidden broken chosen done gone made found held built
bound left meant said told spread split stuck
required optional mandatory needed necessary missing empty blank unset null nil undefined true false yes ok okay
valid invalid wrong right correct incorrect fine good bad weak strong long short plain simple obvious complex
secure insecure safe unsafe risky secret private public sensitive confidential restricted internal external
visible shared personal unique random static dynamic temporary permanent global local remote
unknown available unavailable ready stale fresh current latest old new default standard special generic
common usual typical normal important critical cheap expensive free constant identical similar legacy obsolete
easy hard trivial memorable mine yours ours theirs hers
lowercase uppercase alphanumeric numeric case value values string str text number int integer bool boolean
bytes object field env environment config file variable var
below above attached inside outside elsewhere somewhere nowhere everywhere
""".split())

# Terms of the trade that follow "tokens are", "the secret is", and are not secrets.
_TECH = set("""
jwt jwts uuid uuids uuidv4 ulid ulids oauth oauth1 oauth2 oidc saml sso pkce hmac rsa ecdsa ed25519 rs256 hs256
es256 sha1 sha256 sha512 sha-256 md5 bcrypt scrypt argon2 argon2id pbkdf2 aes aes256 aes-256 aes-256-gcm p-256
base64 base64url hex plaintext cleartext utf-8 utf8 utf-16 utf16 ascii json yaml xml url urls uri http https
http2 opaque bearer stateless stateful ephemeral totp hotp csrf xsrf cors ssl tls mtls x509 pem jwk jwks kms
vault 1password lastpass bitwarden keychain doppler infisical sops dotenv gitignored ci github gitlab aws gcp
azure heroku vercel netlify docker kubernetes k8s redis postgres mysql sqlite mongo mongodb dynamodb s3 ec2 iam
ipv4 ipv6 i18n l10n a11y e2e python3 node18 node20 node22 log4j web3 x86_64 arm64 amd64 aarch64 tiktoken
basic digest auth0 cl100k_base o200k_base p50k_base
""".split())

# Endings of adjectives and participles: "rotated", "expiring", "configurable", "sensitive".
_ENGLISH_ENDINGS = ("ed", "en", "ing", "able", "ible", "ive", "ous", "ful", "less", "ent", "ant", "ary", "ory", "ly")
# A number with a unit, an ordinal or a status range: "12 characters", "256-bit", "15m", "3rd", "4xx".
_MEASURE = re.compile(
    r"(?i)^\d+(?:[.,]\d+)?[ -]?(?:k|kb|mb|gb|tb|bits?|bytes?|chars?|characters?|digits?|letters?|words?|days?|d|"
    r"hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s|ms|weeks?|w|months?|years?|y|x|%|st|nd|rd|th|xx)$")
# Versions and standard names: ES2022, RS256, py39, v1.2.3, 3rd-party.
_VERSIONISH = re.compile(r"^(?:[A-Za-z]{1,3}[-_]?\d{1,4}[A-Za-z]?|v?\d+(?:\.\d+)+(?:[-+][\w.]+)?|"
                         r"\d+(?:st|nd|rd|th)(?:-\w+)?)$")
_PATHLIKE = re.compile(r"^(?:~|\.{1,2})?/[\w.@~/-]*$|^[\w.-]+(?:/[\w.@-]+)+\.[A-Za-z]{1,6}$|"
                       r"^[\w-]+\.[A-Za-z]{1,6}$|^https?://[^\s@]*$")
# Stand-ins for a secret: never a secret themselves.
_STAND_INS = {"example", "sample", "placeholder", "dummy", "todo", "tbd", "n/a", "redacted", "masked", "secret_here",
              "your-token", "your-key", "your-password"}
# Types: `password: string`, `api_key: SecretStr`. Only in code: "the password is password" is a password.
_TYPE_WORDS = {
    "string", "str", "number", "int", "integer", "float", "bool", "boolean", "bytes", "any", "unknown", "object",
    "optional", "secretstr", "secretbytes", "text", "varchar", "char", "none", "null", "nil", "undefined",
    "true", "false", "required", "hidden", "password", "secret", "masked",
}
# Values that are never a secret, given to a name that is: PASSWORD_REQUIRED=true, token: none.
_NOT_A_VALUE = {"true", "false", "yes", "no", "on", "off", "null", "none", "nil", "undefined", "empty",
                "required", "optional", "n/a", "na", "tbd", "todo"}

# ---------------------------------------------------------------- secret names in code and config

_NAME_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_SECRET_NAME_WORDS = {
    "secret", "secrets", "token", "password", "passwords", "passwd", "pwd", "pw", "pass", "passphrase",
    "passcode", "credential", "credentials", "creds", "cred", "apikey", "secretkey", "privatekey",
    "accesskey", "authtoken", "accesstoken", "apitoken", "salt", "signature", "sig", "dsn", "authorization",
}
# A secret word with a prefix glued on, as env names often have: PGPASSWORD, GHTOKEN, CLIENTSECRET.
_GLUED_SECRET = re.compile(r"^[a-z0-9]{2,}?(?:password|passwd|passphrase|passcode|pwd|pw|secret|token|apikey|"
                           r"secretkey|privatekey|authtoken|accesstoken|apitoken|credentials?|creds)s?$")
# The shell's own folders: PWD=/app is never a secret.
_SHELL_NAMES = {"pwd", "oldpwd"}
_KEY_QUALIFIERS = {
    "api", "access", "secret", "private", "signing", "encryption", "master", "license", "licence", "deploy",
    "ssh", "session", "client", "app", "service", "account", "admin", "root", "webhook", "auth", "jwt", "hmac",
}
# A last word that makes a name about a secret, not the secret itself: TOKEN_TTL, max_tokens.
_NOT_THE_SECRET = {
    "ttl", "expiry", "expires", "expiration", "lifetime", "length", "len", "min", "max", "count", "limit",
    "limits", "size", "type", "types", "url", "uri", "endpoint", "header", "name", "names", "id", "ids",
    "arn", "path", "file", "dir", "policy", "prefix", "suffix", "format", "version", "hint", "label",
    "field", "column", "regex", "pattern", "rule", "rules", "reset", "timeout", "duration", "age",
    "rotation", "enabled", "disabled", "required", "strategy", "provider", "store", "manager", "env",
    "var", "mode", "scope", "scopes", "budget", "usage", "window", "cache", "issuer", "audience",
    "algorithm", "alg", "encoding", "location", "rate", "tokens", "ref", "source", "backend", "kind", "flag",
    "hash", "hashes", "digest", "rounds", "cost", "iterations", "check", "validator", "confirmation",
    "confirm", "strength", "changed", "updated", "created", "at", "days", "hours", "minutes", "seconds", "ms",
}

# NAME=value, NAME: value, "name": "value", --name=value.
_ASSIGN = re.compile(
    r"(?<![\w.-])(?:--?)?(?P<name>[A-Za-z][A-Za-z0-9_.-]{0,60}?)(?P<sep>[\"']?[ \t]*[:=][ \t]*)"
    r"(?P<value>\"[^\"\n]{1,120}\"|'[^'\n]{1,120}'|`[^`\n]{1,120}`|[^\s\"'`,;()\[\]{}<>]{3,})")
# password: str = "hunter2"
_TYPED = re.compile(
    r"(?<![\w.-])(?P<name>[A-Za-z_][\w.-]{0,60}?)[ \t]*:[ \t]*[A-Za-z_][\w\[\]., |]{0,40}?[ \t]*=[ \t]*"
    r"(?P<value>\"[^\"\n]{1,120}\"|'[^'\n]{1,120}'|[^\s\"'`,;()\[\]{}<>]{3,})")
# --name value
_FLAG = re.compile(r"(?<!\S)--?(?P<name>[A-Za-z][A-Za-z0-9_-]{1,40})[ \t]+"
                   r"(?P<value>\"[^\"\n]{1,120}\"|'[^'\n]{1,120}'|[^\s\"'-][^\s\"']{2,})")

# ---------------------------------------------------------------- secrets said in a sentence

# What people call a secret when they say one: "the wifi password", "our API token", "the deploy key".
_SPOKEN = (
    r"(?:pass(?:word|phrase|code)s?|passwd|pwd|pw|(?-i:PINs?)|pin[ _-]?(?:code|number)s?"
    r"|(?:api|access|secret|private|signing|encryption|master|licen[cs]e|product|activation|deploy|ssh|gpg|pgp"
    r"|session|client|admin|root|webhook|wi-?fi|wpa2?|wep|network|router|recovery)[ _-]?keys?"
    r"|(?:secret|token|credential|cred)s?"
    r"|(?:2fa|otp|mfa|verification|recovery|backup)[ _-]?codes?"
    r"|seed[ _-]?phrase|recovery[ _-]?phrase|mnemonic|salt)"
)
_PASSWORDISH = re.compile(r"(?i)pass|pwd|^pw$|pin|code|phrase|mnemonic")
_PASSPHRASE = re.compile(r"(?i)passphrase|seed|recovery[ _-]?phrase|mnemonic")
# Nouns that turn the secret's name into a modifier: "password manager", "token budget", "secret sauce".
_HEADS = (
    r"managers?|fields?|polic(?:y|ies)|hash(?:es|ing)?|resets?|stores?|vaults?|rotation|length|strength|"
    r"requirements?|rules?|prompts?|forms?|inputs?|flows?|files?|paths?|types?|formats?|names?|ids?|headers?|"
    r"counts?|counters?|limits?|budgets?|generators?|checks?|validation|expiry|expiration|lifetime|ttl|"
    r"endpoints?|urls?|providers?|services?|scopes?|schemes?|strateg(?:y|ies)|refresh|cache|cookies?|"
    r"algorithms?|scanning|scanners?|exchange|auth|authentication|login|protection|buckets?|usage|logic|"
    r"handling|helpers?|middleware|module|class|table|column|model|schema|settings?|config|env|variables?|"
    r"size|prefix|suffix|template|examples?|placeholders?|docs?|documentation|page|screen|dialog|modal|button|"
    r"link|emails?|issues?|bugs?|tickets?|leaks?|tests?|specs?|support|features?|sauce"
)
_VALUE = r"(?P<value>\"[^\"\n]{1,120}\"|'[^'\n]{1,120}'|`[^`\n]{1,120}`|[\"'`]?[^\s\"'`]+)"
_CONNECTOR = (
    r"(?:(?:\bis[ \t]+set[ \t]+to|\bset[ \t]+to|\b(?:has[ \t]+been[ \t]+)?changed[ \t]+to|\bshould[ \t]+be"
    r"|\bwill[ \t]+be|\bis|\bwas|\bare|\bwere|\bequals|\bbecomes)\b[ \t]*[:=]?|->|=>|→|:|=)"
)
# "the staging password is hunter2", "API token for staging: ...", "the deploy key (prod) = ..."
_SAID = re.compile(
    r"(?i)\b(?P<key>" + _SPOKEN + r")\b"
    r"(?P<filler>[ \t]*\([^()\n]{0,40}\)"
    r"|[ \t]+(?!(?:" + _HEADS + r")\b)(?:[^.:=!?;,\n()]|\.(?=\w)){1,60}?)?"
    r"[ \t]*(?P<conn>" + _CONNECTOR + r")[ \t]*" + _VALUE)
# "password hunter2", "the deploy key, 5f9a7c3e1b, ..."
_SAID_BARE = re.compile(r"(?i)\b(?P<key>" + _SPOKEN + r")\b[ \t]*[,–—-]?[ \t]+" + _VALUE)
# "log in with password swordfish"
_SAID_WITH = re.compile(
    r"(?i)\b(?:with|using|use|via)[ \t]+(?:(?:the|a|an|our|my|this|that)[ \t]+)?(?:[\w-]+[ \t]+){0,2}?"
    r"(?P<key>" + _SPOKEN + r")[ \t]+" + _VALUE)
# "use hunter2 as the staging password", "hunter2 is our password"
_SAID_BEFORE = re.compile(
    r"(?i)(?<![^\s(\"'`])" + _VALUE + r"[ \t]+(?:is|as)[ \t]+(?:the|our|my|your|their|a|an)[ \t]+"
    r"(?:[\w-]+[ \t]+){0,3}?(?P<key>" + _SPOKEN + r")\b(?![ \t]*(?:" + _HEADS + r")\b)(?![-'’])")
# "login admin:hunter2", "credentials are test@example.com:Hunter2!"
_SAID_AUTH = re.compile(
    r"(?i)\b(?:basic[ \t]+auth|auth|login|log[ \t]+in|logon|sign[ \t]+in|credentials?|creds|account|"
    r"user(?:name)?)\b[^\n]{0,40}?(?<![\w/:@.-])(?P<user>[\w.@+-]{1,64}):(?P<value>[^\s:/@,;]{3,})")
# A line names a secret when it holds one of these words, alone or inside a name: "admin login",
# "basic auth", "DB_PASSWORD", "authToken". Not "author", "keyboard" or "OAuth".
_SECRET_WORD = re.compile(
    r"(?<![A-Za-z])(?i:pass(?:word|wd|phrase|code)s?|pwd|pw|secrets?|tokens?|credentials?|creds?|"
    r"api[ _-]?keys?|keys?|auth(?:entication|orization)?|logins?|log[ -]?in|sign[ -]?in|pins?|"
    r"(?:2fa|otp|mfa|backup|recovery|verification)[ _-]?codes?|seed[ _-]?phrase|mnemonic|salt|"
    r"signatures?|dsn)(?![a-z])"
    # glued to a prefix, as in env names: PGPASSWORD, GHTOKEN (not OLDPWD, the shell's last folder)
    r"|(?<![A-Za-z0-9_])(?!OLDPWD\b)[A-Z][A-Z0-9]+?(?:PASSWORD|PASSWD|PASSPHRASE|PWD|PW|SECRET|TOKEN)S?(?![A-Za-z0-9])")
# Words with digits or symbols that are still not passwords.
_NOT_PASSWORD_SHAPED = [
    re.compile(r"^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$"),                                   # an email address
    re.compile(r"^@?[\w./-]+@v?\d+(?:\.\d+)*(?:[-+][\w.]+)?$"),                       # react@18.2.0
    re.compile(r"^[\w.-]+:\d{2,5}$"),                                                 # localhost:8080
    re.compile(r"^[a-z0-9./_-]+:(?:v?\d+(?:\.\d+)*(?:-[a-z0-9.]+)*|latest|stable|lts)$"),  # postgres:15-alpine
    re.compile(r"^(?:[\w.<>{}*-]+/){2,}[\w.<>{}*-]*$"),                               # src/v2/auth, a/<id>.png
    re.compile(r"^[a-z0-9_-]+(?:\.[a-z0-9_-]+)+$"),                                   # db.t3.micro, 1.2.x
    re.compile(r"^[A-Za-z_][\w-]*(?:\.[A-Za-z_][\w-]*)+$"),                            # node.js, TotpService.v2
    re.compile(r"^[A-Z][A-Z0-9]+-\d+$|^CVE-\d{4}-\d+$"),                              # JIRA-1234, CVE ids
    re.compile(r"^0x[0-9a-fA-F]+$"),                                                  # a hex literal
    re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ][\d:.]+Z?)?$|^\d{1,2}:\d{2}(?::\d{2})?$"),     # dates and times
    re.compile(r"^[#@][\w.-]+$"),                                                     # #ops, @maria, #123
]
_CLAUSE_END = re.compile(r"[,.;!?\n]")

# ---------------------------------------------------------------- random-looking strings

# Long runs of token characters, '/' and '+' included for base64. Not part of a path or a URL
# (nothing glued on before), and not a file name (no '.ext' after).
_CANDIDATE = re.compile(r"(?<![\w/+.-])[A-Za-z0-9_+/-]{16,}={0,2}(?![\w/+=-]|\.\w)")

# ---------------------------------------------------------------- .env files

_ENV_FILE = re.compile(r"^\.env(?:rc|\..+)?$")  # .env, .env.local, .env.production, .envrc
_ENV_EXAMPLE = re.compile(r"\.(?:example|sample|template|dist|defaults?)$", re.IGNORECASE)
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(.*?)\s*$")
_SECRETISH_ENV_NAME = re.compile(
    r"(?i)(secret|token|pass|pwd|key|auth|credential|private|signature|salt|dsn|cookie|session|cert)")
# Config words never worth hiding: hiding them would blank ordinary words in every line kept.
_COMMON_VALUES = {
    "true", "false", "yes", "no", "on", "off", "null", "none", "nil", "undefined", "empty",
    "localhost", "development", "production", "staging", "test", "testing", "local", "dev", "prod",
    "debug", "info", "warn", "warning", "error", "trace",
    "file", "files", "sync", "async", "redis", "mysql", "postgres", "postgresql", "sqlite", "memory",
    "database", "array", "cookie", "smtp", "log", "public", "private", "lax", "strict", "single",
    "stack", "daily", "http", "https", "utf8", "utf-8", "password", "secret", "admin", "root", "user",
    "guest", "default",
}
_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next",
              "target", "vendor", ".claude"}


# ---------------------------------------------------------------- deciding

def _entropy(text: str) -> float:
    counts = {c: text.count(c) for c in set(text)}
    n = len(text)
    return -sum((k / n) * math.log2(k / n) for k in counts.values())


def _looks_random(token: str) -> bool:
    """A long string that reads like a key, not like words, a path or an identifier."""
    core = token.rstrip("=")
    if re.fullmatch(r"[0-9a-fA-F]{32,}", core):
        return True
    if len(core) < 16 or core.startswith("/") or "//" in core:
        return False
    if core.count("_") + core.count("-") >= 3:  # words_joined_like_this, version-1-2-3
        return False
    letters = [c for c in core if c.isalpha()]
    digits = sum(c.isdigit() for c in core)
    # Digits and letters shuffled through each other: 8f2k9x7q4m1n6b3v.
    switches = sum(1 for a, b in zip(core, core[1:]) if a.isalnum() and b.isalnum() and a.isdigit() != b.isdigit())
    if digits >= 4 and len(letters) >= 4 and switches >= 4 and _entropy(core) >= 3.3:
        return True
    # Upper and lower case shuffled: short lowercase runs between many capitals, as in base64
    # (wJalrXUtnFEMI/K7MDENG/...). Identifiers have words between fewer capitals (UserProfileCard).
    runs = re.findall(r"[a-z]+", core)
    if len(core) >= 20 and len(runs) >= 3 and letters:
        upper = sum(c.isupper() for c in letters) / len(letters)
        short = sum(1 for run in runs if len(run) <= 2) / len(runs)
        if 0.3 <= upper <= 0.85 and short >= 0.5 and _entropy(core) >= 3.5:
            return True
    return False


def _placeholder(value: str, code: bool) -> bool:
    """A stand-in for a secret, a reference to where it lives, or (in code) a type: not a secret."""
    v = value.strip().strip("\"'`")
    low = v.lower()
    return (not v or v[0] in "$<{%[(" or low in _STAND_INS or (code and low in _TYPE_WORDS)
            or re.fullmatch(r"[xX*.#_-]+", v) is not None
            or re.fullmatch(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+", v) is not None  # the name of an env var
            or low.startswith(("process.env", "os.environ", "os.getenv", "env.", "env(", "secrets.", "vars.",
                               "import.meta.env", "config.", "settings.")))


def _shaped(value: str) -> bool:
    """Shaped like a secret: letters with digits, symbols, mixed case, or one long run."""
    has_digit = any(c.isdigit() for c in value)
    has_alpha = any(c.isalpha() for c in value)
    return ((has_digit and has_alpha and len(value) >= 4)
            or (re.search(r"[!@#$%^&*+=~?/\\|]", value) is not None and len(value) >= 4)
            or re.search(r"[a-z][A-Z]|[A-Z].*[a-z].*[A-Z]", value) is not None
            or len(value) >= 16)


def _descriptive(word: str) -> bool:
    """A word that describes rather than names: "required", "rotated", "case"."""
    low = word.lower()
    return low in _COMMON or low in _TECH or (len(low) >= 5 and low.endswith(_ENGLISH_ENDINGS))


def _spoken_secret(value: str, quoted: bool, key: str, loose: bool) -> bool:
    """Is `value`, said next to a secret's name, the secret itself?

    loose: it came after "is", "was" or ":", so a plain word counts too. Otherwise (a name
    followed straight by a value) only something shaped like a secret does."""
    if not value or _placeholder(value, code=False):
        return False
    if quoted:
        return len(value) >= 3
    if _looks_random(value):
        return True
    low = value.lower()
    if low in _COMMON or low in _TECH or _MEASURE.match(value) or _PATHLIKE.match(value):
        return False
    digits = re.sub(r"[ -]", "", value)
    if digits.isdigit():  # a PIN or a passcode; for tokens only a long one, not a count of tokens
        return len(digits) >= (8 if "token" in key.lower() else 4)
    if re.search(r"(?i)-(?:\w*ed|based|only|wide|level|bound|side|less|safe|specific|scoped|free|like|style|"
                 r"time|term|facing)$", value):
        return False  # "Vault-managed", "token-based", "read-only"
    if _shaped(value):
        return True
    if not loose or not value.isalpha() or len(value) < 4:
        return False
    # After "the password is", only participles describe it ("hashed", "expiring"); a word like
    # "butterfly" is the password. After "the token is", more endings describe ("ephemeral").
    endings = ("ed", "ing") if _PASSWORDISH.search(key) else _ENGLISH_ENDINGS
    return not (len(low) >= 5 and low.endswith(endings))


def _joined_words(word: str) -> bool:
    """Words joined by '-' or '_' with only short or known pieces: db-replica-2, us-east-1,
    claude-sonnet-4-5, x86_64, HMAC-SHA256. Not Tr0ub4dor-3."""
    parts = re.split(r"[-_]", word)
    return len(parts) > 1 and all(
        p and (p.isalpha() or (p.isalnum() and len(p) <= 4) or p.lower() in _TECH) for p in parts)


def _short_hash(word: str) -> bool:
    """A short commit hash (a1b2c3d, 3f2a9c1e8b7d): hex digits and letters mixed, 7 to 12 long."""
    switches = sum(1 for a, b in zip(word, word[1:]) if a.isdigit() != b.isdigit())
    return re.fullmatch(r"[0-9a-f]{7,12}", word) is not None and switches >= 2


def _password_shaped(word: str) -> bool:
    """Letters with digits, or letters with symbols: Tr0ub4dor&3, Pa55word!2024, demo/Spring2024!.
    Not versions, hosts, paths, emails, issue keys, dates, short commit hashes or joined words."""
    if len(word) < 5:
        return False
    if _looks_random(word):
        return True
    low = word.lower()
    if (_placeholder(word, code=False) or low in _COMMON or low in _TECH or _MEASURE.match(word)
            or _PATHLIKE.match(word) or _VERSIONISH.match(word) or _joined_words(word) or _short_hash(word)
            or any(p.match(word) for p in _NOT_PASSWORD_SHAPED)):
        return False
    has_digit = any(c.isdigit() for c in word)
    has_alpha = any(c.isalpha() for c in word)
    if has_digit and has_alpha:
        return True
    return (has_alpha and re.search(r"[!@#$%^&*+=~?|\\]", word) is not None
            and re.fullmatch(r"[A-Za-z]+[!?.]+", word) is None)


def _secret_name(name: str) -> bool:
    """Does a name in code or config hold a secret? DB_PASSWORD yes, TOKEN_TTL and max_tokens no."""
    words = [w.lower() for w in _NAME_WORDS.findall(name)]
    if not words or words[-1] in _NOT_THE_SECRET or name.lower() in _SHELL_NAMES:
        return False
    for i, word in enumerate(words):
        if word in _SECRET_NAME_WORDS or _GLUED_SECRET.match(word):
            return True
        if word in ("key", "keys") and i > 0 and words[i - 1] in _KEY_QUALIFIERS:
            return True
    return False


def _assigned_secret(value: str) -> bool:
    """A value given to a secret's name in code or config."""
    if len(value) < 3 or _placeholder(value, code=True):
        return False
    low = value.lower()
    return not (low in _NOT_A_VALUE or low in _TECH or _MEASURE.match(value))


def _value_span(text: str, start: int, end: int) -> Tuple[int, int, bool]:
    """The value without wrapping quotes, brackets or trailing punctuation; and whether it was quoted.
    A trailing '!' or '?' stays: it may belong to the password."""
    raw = text[start:end]
    if len(raw) >= 2 and raw[0] in "\"'`" and raw[-1] == raw[0]:
        return start + 1, end - 1, True
    while end > start and text[end - 1] in ".,;:)]}>\"'`":
        end -= 1
    while start < end and text[start] in "([{<\"'`":
        start += 1
    return start, end, False


def _kind(key: str) -> str:
    low = key.lower()
    if low in ("pwd", "pw") or any(w in low for w in ("pass", "pin", "log", "sign", "auth", "cred")):
        return "a password"
    if "token" in low:
        return "a token"
    if "key" in low:
        return "a key"
    return "a secret value"


# ---------------------------------------------------------------- finding

def _secret_lines(text: str) -> List[Span]:
    """In a line that names a secret, every password-shaped word, wherever it stands:
    "admin login: root / Tr0ub4dor&3", "The SMTP password, by the way, is Pa55word!2024"."""
    found: List[Span] = []
    offset = 0
    for line in text.split("\n"):
        cue = _SECRET_WORD.search(line)
        if cue:
            for match in re.finditer(r"\S+", line):
                raw = match.group(0)
                if "=" in raw or "://" in raw or re.search(r"\w\(", raw):
                    continue  # assignments, URLs and calls have their own checks
                start, end = match.start(), match.end()
                while start < end and line[start] in "\"'`*_~([{<":
                    start += 1
                while end > start and line[end - 1] in "\"'`*_~)]}>.,;:":
                    end -= 1
                if _password_shaped(line[start:end]):
                    found.append((offset + start, offset + end, _kind(cue.group(0))))
        offset += len(line) + 1
    return found


def _word_run(text: str, start: int, end: int) -> bool:
    """Three or more plain words with at most one describing word: a passphrase."""
    words = text[start:end].split()
    return (len(words) >= 3 and all(w.isalpha() for w in words)
            and sum(1 for w in words if _descriptive(w)) <= 1)


def _passphrase_after(text: str, start: int, key: str, quoted: bool) -> List[Span]:
    """"the wifi password is correct horse battery staple": the words up to a small word or a comma."""
    if quoted or not _PASSWORDISH.search(key):
        return []
    clause = _CLAUSE_END.search(text, start)
    end = clause.start() if clause else len(text)
    if _PASSPHRASE.search(key):  # a seed phrase can hold any words
        return [(start, end, "a password")] if text[start:end].strip() else []
    run_end = start
    for word in re.finditer(r"\S+", text[start:end]):
        if word.group(0).lower() in _FUNCTION or not word.group(0).isalpha():
            break
        run_end = start + word.end()
    return [(start, run_end, "a password")] if _word_run(text, start, run_end) else []


def _passphrase_before(text: str, end: int, key: str) -> List[Span]:
    """"correct horse battery staple is the wifi password": the words before it."""
    if not _PASSWORDISH.search(key):
        return []
    start = end
    for word in reversed(list(re.finditer(r"\S+", text[:end]))):
        if word.group(0).lower() in _FUNCTION or not word.group(0).isalpha():
            break
        start = word.start()
    return [(start, end, "a password")] if start < end and _word_run(text, start, end) else []


def _assignments(text: str) -> List[Span]:
    found: List[Span] = []
    for pattern in (_ASSIGN, _TYPED, _FLAG):
        for match in pattern.finditer(text):
            name = match.group("name")
            if not _secret_name(name):
                continue
            start, end, quoted = _value_span(text, *match.span("value"))
            value = text[start:end]
            sep = match.group("sep") if pattern is _ASSIGN else "="
            code_like = "=" in sep or quoted or any(c in name for c in "_.-") or name.isupper()
            if code_like:
                if _assigned_secret(value):
                    found.append((start, end, "a secret value"))
                continue
            # "Password: hunter2" in prose reads like a sentence.
            if _spoken_secret(value, quoted, name, loose=True):
                found.append((start, end, _kind(name)))
    for match in _MYSQL_P.finditer(text):
        found.append((match.start(1), match.end(1), "a password"))
    return found


def _sentences(text: str) -> List[Span]:
    found: List[Span] = []
    for match in _SAID.finditer(text):
        key = match.group("key")
        start, end, quoted = _value_span(text, *match.span("value"))
        plural = re.match(r"(?i)are|were", match.group("conn")) is not None
        if _spoken_secret(text[start:end], quoted, key, loose=not plural):
            found.append((start, end, _kind(key)))
        found.extend(_passphrase_after(text, start, key, quoted))
    for match in _SAID_BARE.finditer(text):
        start, end, quoted = _value_span(text, *match.span("value"))
        if _spoken_secret(text[start:end], quoted, match.group("key"), loose=False):
            found.append((start, end, _kind(match.group("key"))))
    for match in _SAID_WITH.finditer(text):
        start, end, quoted = _value_span(text, *match.span("value"))
        value = text[start:end]
        if not quoted and (re.fullmatch(_HEADS, value, re.IGNORECASE) or _descriptive(value)
                           or value.lower().endswith("ion")):
            continue
        if _spoken_secret(value, quoted, match.group("key"), loose=True):
            found.append((start, end, _kind(match.group("key"))))
    for match in _SAID_BEFORE.finditer(text):
        start, end, quoted = _value_span(text, *match.span("value"))
        key = match.group("key")
        if _spoken_secret(text[start:end], quoted, key, loose=True):
            found.append((start, end, _kind(key)))
        found.extend(_passphrase_before(text, end, key))
    for match in _SAID_AUTH.finditer(text):
        start, end, quoted = _value_span(text, *match.span("value"))
        value = text[start:end]
        pair = match.group("user") + ":" + value
        if any(p.match(pair) for p in _NOT_PASSWORD_SHAPED):
            continue  # localhost:8080, postgres:15-alpine
        if _spoken_secret(value, quoted, "password", loose=True):
            found.append((start, end, "a password"))
    return found


def _url_secrets(text: str) -> List[Span]:
    found: List[Span] = []
    for match in _USER_FLAG.finditer(text):
        if not match.group(1).isdigit():  # `docker run -u 1000:1000` is a user id
            found.append((match.start(1), match.end(1), "a password"))
    for url in _URL.finditer(text):
        if not _URL_SECRET_CUE.search(url.group(0)):
            continue
        host_end = text.find("/", url.start() + url.group(0).find("//") + 2, url.end())
        if host_end == -1:
            continue
        for part in _URL_PART.finditer(text, host_end, url.end()):
            token = part.group(0)
            mixed = any(c.isdigit() for c in token) and any(c.isalpha() for c in token)
            if _looks_random(token) or (len(token) >= 20 and mixed):
                found.append((part.start(), part.end(), "a token in a URL"))
    return found


# ---------------------------------------------------------------- .env values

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


# ---------------------------------------------------------------- API

# When two findings overlap, the more specific name wins: "a GitHub token" over "a token", and
# anything over "a random-looking token", which the session start does not report on its own.
_RANK = {kind: 0 for kind, _ in _KNOWN}
_RANK.update({"a basic auth header": 0, "a password in a URL": 1, "a token in a URL": 1, "a value from .env": 2,
              "a random-looking token": 4})


def _merge(spans: List[Span]) -> List[Span]:
    merged: List[Span] = []
    for start, end, kind in sorted(spans):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            last = merged[-1]
            best = last[2] if _RANK.get(last[2], 3) <= _RANK.get(kind, 3) else kind
            merged[-1] = (last[0], max(last[1], end), best)
        else:
            merged.append((start, end, kind))
    return merged


def find(text: str, env: Iterable[str] = ()) -> List[Span]:
    """Spans of text that hold a secret, as (start, end, what it looks like)."""
    if not text:
        return []
    spans: List[Span] = []
    for kind, pattern in _KNOWN:
        spans.extend((m.start(), m.end(), kind) for m in pattern.finditer(text))
    for m in _BASIC_AUTH.finditer(text):
        token = m.group(0)
        if any(c.isdigit() or c in "+/=" for c in token) or sum(c.isupper() for c in token[1:]) >= 2:
            spans.append((m.start(), m.end(), "a basic auth header"))
    spans.extend((m.start(1), m.end(1), "a password in a URL") for m in _URL_CREDS.finditer(text))
    spans.extend(_url_secrets(text))
    spans.extend(_assignments(text))
    spans.extend(_sentences(text))
    spans.extend(_secret_lines(text))
    spans.extend((m.start(), m.end(), "a random-looking token")
                 for m in _CANDIDATE.finditer(text) if _looks_random(m.group(0)))
    for value in env:
        if value:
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
    """True when a line holds a secret and too little is left without it to be worth keeping:
    "Wifi password is <secret>" says nothing once the secret is gone."""
    clean, kinds = scrub(text, env)
    if not kinds:
        return False
    rest = re.findall(r"[A-Za-z]{2,}", clean.replace(REDACTED, " "))
    words = [w for w in rest if w.lower() not in _FUNCTION and not re.fullmatch(_SPOKEN, w, re.IGNORECASE)]
    return len(words) < 3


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
