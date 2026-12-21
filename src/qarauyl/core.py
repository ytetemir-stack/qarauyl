"""Turning what the checks see into as few messages as possible.

Checks know nothing about messages: each run they return findings ("this is bad", "this is fine").
The engine remembers what was reported, waits out short hiccups, and says each thing once.
"""

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Finding:
    """One watched condition. ``ok=None`` means "cannot tell now": nothing opens or closes."""

    key: str  # "kind:subject", unique
    subject: str  # what /mute applies to
    ok: bool | None
    title: str = ""
    detail: str = ""
    quote: str = ""  # log lines, shown as code
    recovered: str = ""
    hold: float = 0  # how long it must stay bad before anyone hears about it


@dataclass
class Notice:
    """Something worth one silent message that has no "recovered" state."""

    subject: str
    title: str
    detail: str = ""
    quote: str = ""


@dataclass
class Changes:
    opened: list[dict[str, Any]] = field(default_factory=list)
    closed: list[dict[str, Any]] = field(default_factory=list)
    reminded: list[dict[str, Any]] = field(default_factory=list)


def is_muted(state: dict[str, Any], subject: str, now: float) -> bool:
    return any(state["muted"].get(name, 0) > now for name in (subject, "all"))


def reconcile(state: dict[str, Any], findings: list[Finding], now: float, remind_every: float) -> Changes:
    changes = Changes()
    incidents, pending = state["incidents"], state["pending"]
    for finding in findings:
        key = finding.key
        if finding.ok is None:
            continue
        if finding.ok:
            pending.pop(key, None)
            incident = incidents.pop(key, None)
            if incident and incident["announced"]:
                changes.closed.append(incident | {"recovered": finding.recovered, "closed": now})
            continue
        since = pending.setdefault(key, now)
        if key not in incidents:
            if now - since < finding.hold:
                continue
            state["counter"] += 1
            incidents[key] = {"id": state["counter"], "key": key, "since": since, "announced": 0, "message_id": None}
        incidents[key].update(subject=finding.subject, title=finding.title, detail=finding.detail, quote=finding.quote)

    for incident in incidents.values():
        if is_muted(state, incident["subject"], now):
            continue
        if not incident["announced"]:
            incident["announced"] = now
            changes.opened.append(incident)
        elif now - incident["announced"] >= remind_every:
            incident["announced"] = now
            changes.reminded.append(incident)
    return changes


def drop(state: dict[str, Any], key: str) -> None:
    """Forget a condition without a "recovered" message."""
    state["incidents"].pop(key, None)
    state["pending"].pop(key, None)
