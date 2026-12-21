"""Keeping secrets out of the messages: logs love to print tokens."""

import re

MASK = "•••"

_PATTERNS = [
    re.compile(r"\d{6,}:[A-Za-z0-9_-]{30,}"),  # Telegram bot token, also inside .../bot<token>/...
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"),  # Anthropic and similar API keys
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_\w{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*"),  # JWT
    re.compile(r"(?i)(?<=bearer )[\w.~+/=-]{8,}"),
    re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),  # user:password@host
]
_ASSIGNMENT = re.compile(
    r"(?i)([\w-]*(?:password|passwd|secret|token|api[_-]?key)[\"']?\s*[=:]\s*[\"']?)([^\s\"',;&]{6,})"
)
_SECRET_NAME = re.compile(r"(?i)token|key|secret|pass|salt|credential|dsn|database_url")


def secret_values(env: list[str]) -> set[str]:
    """Values of a container's variables whose names look secret (``NAME=value`` lines)."""
    pairs = (line.partition("=") for line in env)
    return {value for name, _, value in pairs if len(value) >= 8 and _SECRET_NAME.search(name)}


def redact(text: str, known: set[str] | None = None) -> str:
    for value in sorted(known or (), key=len, reverse=True):
        text = text.replace(value, MASK)
    for pattern in _PATTERNS:
        text = pattern.sub(MASK, text)
    return _ASSIGNMENT.sub(lambda match: match[1] + MASK, text)
