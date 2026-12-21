"""Finding errors in log lines and telling a new error from an old one."""

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass

_LEVEL = re.compile(
    r"\b(?:ERROR|CRITICAL|FATAL|PANIC)\b"
    r"|(?i:\blevel[\"']?\s*[=:]\s*[\"']?(?:error|critical|fatal|panic)\b)"
    r"|^(?:panic|fatal error|Unhandled\w*|Uncaught \w*(?:Error|Exception))\b"
)
_TRACEBACK = "Traceback (most recent call last)"
_CHAINED = ("During handling of the above exception", "The above exception was the direct cause")
_PREFIX = re.compile(r"^[\s\[(]*\d{4}[-/]\d\d[-/]\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?[\])]*\s*")
_VARIABLE = [
    (re.compile(r"https?://([^/\s]+)\S*"), r"\1"),
    (re.compile(r"\"[^\"]*\"|(?<!\w)'[^']*'"), "~"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f-]{27}\b", re.I), "#"),
    (re.compile(r"\b(?:0x)?(?=[0-9a-f]*\d)[0-9a-f]{8,}\b", re.I), "#"),
    (re.compile(r"\d+"), "#"),
    (re.compile(r"\s+"), " "),
]


@dataclass
class LogError:
    stamp: str
    text: str

    @property
    def fingerprint(self) -> str:
        """The same for errors that differ only in numbers, ids, addresses and quoted values."""
        text = _PREFIX.sub("", self.text)
        for pattern, replacement in _VARIABLE:
            text = pattern.sub(replacement, text)
        return hashlib.sha1(text.strip().encode(), usedforsecurity=False).hexdigest()[:12]


def find_errors(lines: Iterable[tuple[str, str]], ignore: Iterable[re.Pattern[str]] = ()) -> tuple[list[LogError], str]:
    """Return the errors and, if the log ends inside a traceback, the time that traceback began.

    A Python traceback counts as one error, named by its last line. An ``ERROR ...`` line right
    before it belongs to it, and so do the chained tracebacks that follow.
    """
    ignore = list(ignore)
    errors: list[LogError] = []
    inside = ""  # when the traceback being read began
    header: LogError | None = None  # the ERROR line right above
    chain_header: LogError | None = None  # the line above the traceback read last
    chained = False

    def add(error: LogError) -> bool:
        wanted = not any(pattern.search(error.text) for pattern in ignore)
        if wanted:
            errors.append(error)
        return wanted

    replaceable = False  # the last traceback is in ``errors`` and may get a chained successor

    for stamp, text in lines:
        if _TRACEBACK in text:
            if chained:  # the last exception of a chain names the whole chain
                if replaceable:
                    errors.pop()
                header = chain_header
            chained = False
            inside = header.stamp if header else stamp
            continue
        if inside:
            if not text.strip() or text[0].isspace():
                continue
            title = f"{_strip(header.text)} → {text}" if header else text
            replaceable = add(LogError(stamp, title))
            chain_header, inside, header = header, "", None
            continue
        if text.startswith(_CHAINED):
            chained = True
            continue
        if not text.strip():
            continue
        if header:
            add(header)
            header = None
        chained = False
        if _LEVEL.search(text):
            header = LogError(stamp, text)
    if header and not inside:
        add(header)
    return errors, inside


def _strip(text: str) -> str:
    return _PREFIX.sub("", text)
