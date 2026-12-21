"""Errors in logs: kinds never seen before, and far more of them than usual.

On first sight of a container its last day of logs is read quietly. That is what "usual" means,
so an old noisy error causes no alert, while a new one does from the very first minute.
"""

import re
from collections import Counter
from datetime import datetime
from typing import Any

from ..core import Finding, Notice
from ..docker_api import Docker, DockerError
from ..errors import find_errors
from ..redact import redact
from . import Context

WINDOW = 600
HISTORY = 7 * 86400
LEARN = 86400
FORGET_KIND_AFTER = 30 * 86400
MAX_KINDS = 500
NOTICE_EVERY = 600


def parse_stamp(stamp: str) -> float:
    """Docker's ``2026-12-21T23:38:46.123456789Z``; Python wants at most six digits of a fraction."""
    return datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", stamp).replace("Z", "+00:00")).timestamp()


def check(ctx: Context, docker: Docker) -> None:
    ignore = [re.compile(pattern) for pattern in ctx.config.logs.ignore]
    for name, info in ctx.inspected.items():
        record = ctx.state["logs"].get(name)
        learning = record is None
        if record is None:
            record = {"since": 0, "last": "", "kinds": {}, "recent": [], "buckets": {}, "news": {}, "noticed": 0}
        try:
            if learning:
                lines = docker.logs(info["Id"], since=ctx.now - LEARN, tail=20000)
            else:
                lines = docker.logs(info["Id"], since=record["since"])
        except DockerError:
            continue  # a logging driver that cannot be read
        ctx.state["logs"][name] = record
        _read(ctx, record, [line for line in lines if line[0] > record["last"]], ignore, learning)
        _report(ctx, name, record)


def _read(
    ctx: Context, record: dict[str, Any], lines: list[tuple[str, str]], ignore: list[re.Pattern[str]], learning: bool
) -> None:
    if not lines:
        return
    errors, unfinished = find_errors(lines, ignore)
    if unfinished and unfinished != record.get("unfinished"):
        # The end of the traceback is not written yet: read it whole next time.
        record["unfinished"] = unfinished
        lines = [line for line in lines if line[0] < unfinished]
        errors = [error for error in errors if error.stamp < unfinished]
    if lines:
        record["last"] = lines[-1][0]
        record["since"] = parse_stamp(lines[-1][0]) - 0.001
    if learning:
        started = parse_stamp(lines[0][0]) if lines else ctx.now
        record["started"] = min(started, ctx.now)
    record.setdefault("started", ctx.now)

    kinds, buckets = record["kinds"], record["buckets"]
    for error in errors:
        kind, when = error.fingerprint, parse_stamp(error.stamp)
        text = redact(error.text, ctx.secrets)[:500]
        if kind not in kinds and not learning:
            record["news"][kind] = text
        kinds[kind] = {"text": text, "seen": when}
        bucket = str(int(when // WINDOW))
        buckets[bucket] = buckets.get(bucket, 0) + 1
        record["recent"].append([when, kind])

    for bucket in [b for b in buckets if int(b) * WINDOW < ctx.now - HISTORY]:
        del buckets[bucket]
    old = [kind for kind, value in kinds.items() if value["seen"] < ctx.now - FORGET_KIND_AFTER]
    extra = sorted(kinds, key=lambda kind: kinds[kind]["seen"])[: max(0, len(kinds) - MAX_KINDS)]
    for kind in {*old, *extra}:
        del kinds[kind]


def usual(record: dict[str, Any], now: float) -> int:
    """Errors per ten minutes that this container stays within 95% of the time."""
    current = int(now // WINDOW)
    first = max(int(record.get("started", now) // WINDOW), current - HISTORY // WINDOW)
    # The current window and the one before are what is being judged.
    counts = sorted(record["buckets"].get(str(bucket), 0) for bucket in range(first, current - 1))
    return counts[int(len(counts) * 0.95)] if counts else 0


def _report(ctx: Context, name: str, record: dict[str, Any]) -> None:
    config, texts = ctx.config.logs, ctx.texts
    record["recent"] = [item for item in record["recent"] if ctx.now - item[0] < WINDOW][-5000:]
    count, normal = len(record["recent"]), usual(record, ctx.now)
    threshold = max(config.spike_min, config.spike_factor * normal)
    top = Counter(kind for _, kind in record["recent"]).most_common(3)
    quote = "\n".join(f"{times} × {record['kinds'].get(kind, {}).get('text', '')[:200]}" for kind, times in top)
    ctx.findings.append(
        Finding(
            key=f"errors:{name}",
            subject=name,
            ok=False if count >= threshold else True if count < threshold / 2 else None,
            title=texts("spike", name=name),
            detail=texts("spike_detail", count=count, usual=normal),
            quote=quote if config.show_lines else "",
            recovered=texts("spike_over", name=name),
        )
    )

    news = record["news"]
    if not news:
        return
    # A crash or a stop is about to be reported with the same error in it: do not say it twice.
    if ctx.inspected[name]["State"]["Status"] != "running" or any(notice.subject == name for notice in ctx.notices):
        news.clear()
        return
    if any(f.key == f"loop:{name}" and f.ok is False for f in ctx.findings):
        news.clear()
        return
    if ctx.now - record["noticed"] < NOTICE_EVERY:
        return
    record["noticed"] = ctx.now
    title = texts("new_error", name=name) if len(news) == 1 else texts("new_errors", name=name, count=len(news))
    quote = "\n".join(text[:300] for text in list(news.values())[:3]) if config.show_lines else ""
    ctx.notices.append(Notice(name, title, texts("new_error_detail") if len(news) == 1 else "", quote))
    news.clear()
