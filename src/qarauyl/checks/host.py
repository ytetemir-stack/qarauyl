"""The server itself: disk space and memory."""

import os
from pathlib import Path

from ..core import Finding
from ..texts import size
from . import Context

SAMPLE_EVERY = 3600
HISTORY = 7 * 86400


def read_memory(path: Path = Path("/proc/meminfo")) -> tuple[int, int]:
    """Available and total memory in bytes. Inside a container this is still the whole server."""
    values = {}
    for line in path.read_text().splitlines():
        name, _, rest = line.partition(":")
        values[name] = int(rest.split()[0]) * 1024
    return values["MemAvailable"], values["MemTotal"]


def read_disk(path: str) -> tuple[int, int]:
    """Bytes free for ordinary programs, and in total."""
    stat = os.statvfs(path)
    return stat.f_bavail * stat.f_frsize, stat.f_blocks * stat.f_frsize


def seconds_until_full(samples: list[list[float]], free: float) -> float | None:
    """A straight line through the week's samples, or None if there is under a day of them or no growth."""
    if len(samples) < 2 or samples[-1][0] - samples[0][0] < 86400:
        return None
    start = samples[0][0]
    xs, ys = [when - start for when, _ in samples], [left for _, left in samples]
    mean_x, mean_y = sum(xs) / len(xs), sum(ys) / len(ys)
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True)) / sum((x - mean_x) ** 2 for x in xs)
    return free / -slope if slope < 0 else None


def check(ctx: Context) -> None:
    config, texts = ctx.config.host, ctx.texts
    for path in config.disks:
        try:
            free, total = read_disk(path)
        except OSError:
            continue
        samples = ctx.state["disks"].setdefault(path, [])
        if not samples or ctx.now - samples[-1][0] >= SAMPLE_EVERY:
            samples.append([ctx.now, free])
            samples[:] = [sample for sample in samples if ctx.now - sample[0] <= HISTORY]
        percent = 100 * free / total if total else 100
        detail = texts("disk_detail", path=path, free=size(free), total=size(total), percent=round(percent))
        left = seconds_until_full(samples, free)
        if left is not None and left < 30 * 86400:
            detail += " " + texts("disk_forecast", time=texts.duration(left))
        limit = config.disk_free_percent
        ctx.findings.append(
            Finding(
                key=f"disk:{path}",
                subject="disk",
                ok=False if percent < limit else True if percent >= limit + 2 else None,
                title=texts("disk"),
                detail=detail,
                recovered=texts("disk_over"),
                hold=60,
            )
        )

    free, total = read_memory()
    percent, limit = 100 * free / total, config.memory_free_percent
    ctx.findings.append(
        Finding(
            key="memory:",
            subject="memory",
            ok=False if percent < limit else True if percent >= limit + 3 else None,
            title=texts("memory"),
            detail=texts("memory_detail", free=size(free), total=size(total), percent=round(percent)),
            recovered=texts("memory_over"),
            hold=180,
        )
    )
