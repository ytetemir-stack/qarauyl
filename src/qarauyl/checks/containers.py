"""Containers: gone, stopped, crashing in a loop, unhealthy, running out of their memory limit."""

import socket
from collections.abc import Iterable
from fnmatch import fnmatchcase
from typing import Any

from ..core import Finding, Notice, drop
from ..docker_api import Docker, DockerError
from ..errors import find_errors
from ..redact import redact, secret_values
from ..texts import size
from . import Context

CRASH_NOTICE_EVERY = 3600


def _matches(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatchcase(name, pattern) for pattern in patterns)


def inspect_all(ctx: Context, docker: Docker) -> None:
    """Fill ``ctx.inspected`` with the containers to watch."""
    config = ctx.config.containers
    me = socket.gethostname()
    expected = {bot.container for bot in ctx.config.bot} | ctx.state["containers"].keys()
    for item in docker.containers():
        name = item["Names"][0].lstrip("/") if item.get("Names") else item["Id"][:12]
        if _matches(name, config.exclude) or item["Id"].startswith(me):
            continue
        try:
            info = docker.inspect(item["Id"])
        except DockerError as error:
            if error.status == 404:  # removed a moment ago
                continue
            raise
        ctx.secrets |= secret_values(info["Config"].get("Env") or [])
        policy = info["HostConfig"].get("RestartPolicy", {}).get("Name") or "no"
        listed = _matches(name, config.include) if config.include else policy != "no"
        if listed or name in expected:
            ctx.inspected[name] = info


def check(ctx: Context, docker: Docker) -> None:
    config, known = ctx.config.containers, ctx.state["containers"]
    for name in [name for name in known if _matches(name, config.exclude)]:
        forget(ctx.state, name)

    deaths = _deaths(ctx, docker)
    names = set(known) | set(ctx.inspected)
    names |= {name for name in config.include if not any(char in name for char in "*?[")}
    names |= {bot.container for bot in ctx.config.bot}  # a typo there must not pass for silence
    for name in sorted(names):
        info = ctx.inspected.get(name)
        if info is None:
            known.setdefault(name, {"id": "", "restarts": 0, "crashes": [], "noticed": 0})
            ctx.findings.append(_down(ctx, name, ctx.texts("missing")))
            continue
        _check_one(ctx, docker, name, info, deaths.get(info["Id"], []))


def _deaths(ctx: Context, docker: Docker) -> dict[str, list[dict[str, Any]]]:
    """New events by container id. They hold exit codes that a restart wipes out.

    Read up to this moment, not to the beginning of the round: ``inspect`` waits while Docker cleans up after
    a crash, so it may already count a restart whose event is newer than ``ctx.now``.
    """
    since = max(ctx.state["events_until"] or ctx.state["last_run"], ctx.now - 3600)
    until = ctx.clock()
    result: dict[str, list[dict[str, Any]]] = {}
    try:
        for event in docker.events(since, until):
            result.setdefault(event["Actor"]["ID"], []).append(event)
        ctx.state["events_until"] = until
    except DockerError:
        pass  # a socket proxy may forbid events; only the reasons get vaguer
    return result


def _down(ctx: Context, name: str, reason: str, quote: str = "") -> Finding:
    return Finding(
        key=f"container:{name}",
        subject=name,
        ok=False,
        title=ctx.texts("down", name=name),
        detail=reason,
        quote=quote,
        recovered=ctx.texts("up", name=name),
        hold=ctx.config.containers.down_after,
    )


def _check_one(ctx: Context, docker: Docker, name: str, info: dict[str, Any], events: list[dict[str, Any]]) -> None:
    config, texts, known = ctx.config.containers, ctx.texts, ctx.state["containers"]
    container = info["State"]
    record = known.get(name)
    if record is None or record["id"] != info["Id"]:
        # First seen or redeployed. Restarts that happened before are not news.
        fresh = record is None or not record["id"]
        restarts = info["RestartCount"] if fresh else 0
        record = known[name] = {"id": info["Id"], "restarts": restarts, "crashes": [], "noticed": 0}

    for event in events:
        attributes = event["Actor"].get("Attributes", {})
        if event["Action"] == "die":
            record["exit"] = int(attributes.get("exitCode", 1))
            record["oom"] = record.pop("oom_seen", False)
        elif event["Action"] == "oom":
            record["oom_seen"] = True
        elif event["Action"] == "stop":
            record["by_hand"] = True  # may come a moment before "die" as well as after it
        elif event["Action"] == "start":
            record["by_hand"] = False

    status = container["Status"]
    # RestartCount grows only when Docker restarts a crashed container, never on docker restart.
    crashed = max(0, info["RestartCount"] - record["restarts"])
    record["restarts"] = info["RestartCount"]
    record["crashes"] = [t for t in record["crashes"] if ctx.now - t < config.loop_window] + [ctx.now] * crashed
    looping = len(record["crashes"]) >= config.loop_restarts
    if status in ("running", "restarting") and "exit" in record:
        code, oom = record["exit"], record.get("oom", False)
    else:
        code, oom = container.get("ExitCode", 1), container.get("OOMKilled", False)
    reason = _exit_reason(ctx, code, oom)

    loop_key = f"loop:{name}"
    was_looping = loop_key in ctx.state["incidents"]
    if looping:
        reason_and_count = texts(
            "loop_detail", count=len(record["crashes"]), window=texts.duration(config.loop_window), reason=reason
        )
        quote = _last_error(ctx, docker, name, info)
        title, recovered = texts("loop", name=name), texts("loop_over", name=name)
        ctx.findings.append(Finding(loop_key, name, False, title, reason_and_count, quote, recovered))
        return
    if status == "restarting" or (was_looping and record["crashes"]):
        return  # between crashes: neither fine nor a loop yet
    if status == "running":
        ctx.findings.append(Finding(loop_key, name, True, recovered=texts("loop_over", name=name)))

    if crashed and ctx.now - record["noticed"] >= CRASH_NOTICE_EVERY:
        record["noticed"] = ctx.now
        ctx.notices.append(Notice(name, texts("crash", name=name), reason, _last_error(ctx, docker, name, info)))

    if status == "running":
        ctx.findings.append(Finding(f"container:{name}", name, True, recovered=texts("up", name=name)))
        _check_health(ctx, name, container)
        _check_memory(ctx, docker, name, info)
        return
    if status in ("paused", "created"):
        ctx.findings.append(_down(ctx, name, texts(status)))
        return
    if record.get("by_hand"):
        ctx.findings.append(_down(ctx, name, texts("exit_by_hand")))
        return
    ctx.findings.append(_down(ctx, name, reason, _last_error(ctx, docker, name, info)))


def _exit_reason(ctx: Context, code: int, oom: bool) -> str:
    if oom:
        return ctx.texts("exit_oom")
    if code in (0, 137, 139, 143):
        return ctx.texts(f"exit_{code}")
    if code in (125, 126, 127):
        return ctx.texts("exit_start", code=code)
    return ctx.texts("exit_1", code=code)


def _last_error(ctx: Context, docker: Docker, name: str, info: dict[str, Any]) -> str:
    """The latest error from the log or, failing that, its last lines."""
    if not ctx.config.logs.show_lines:
        return ""
    try:
        lines = docker.logs(info["Id"], tail=60)
    except DockerError:
        return ""
    errors, _ = find_errors(lines)
    if errors:
        return redact(errors[-1].text, ctx.secrets)
    return redact("\n".join(text for _, text in lines[-3:]), ctx.secrets)


def _check_health(ctx: Context, name: str, container: dict[str, Any]) -> None:
    health = container.get("Health")
    if not health:
        drop(ctx.state, f"health:{name}")
        return
    outputs = [entry.get("Output", "").strip() for entry in health.get("Log") or []]
    ctx.findings.append(
        Finding(
            key=f"health:{name}",
            subject=name,
            ok={"healthy": True, "unhealthy": False}.get(health["Status"]),
            title=ctx.texts("unhealthy", name=name),
            quote=outputs[-1] if outputs and ctx.config.logs.show_lines else "",
            recovered=ctx.texts("healthy", name=name),
        )
    )


def _check_memory(ctx: Context, docker: Docker, name: str, info: dict[str, Any]) -> None:
    limit = info["HostConfig"].get("Memory") or 0
    if not limit:
        drop(ctx.state, f"memlimit:{name}")
        return
    try:
        memory = docker.stats(info["Id"]).get("memory_stats", {})
    except DockerError:
        return
    if "usage" not in memory:
        return
    # Like docker stats: file cache does not count, the kernel gives it back on demand.
    details = memory.get("stats", {})
    used = memory["usage"] - details.get("total_inactive_file", details.get("inactive_file", 0))
    percent = round(100 * used / limit)
    threshold = ctx.config.containers.memory_percent
    ctx.findings.append(
        Finding(
            key=f"memlimit:{name}",
            subject=name,
            ok=False if percent >= threshold else True if percent < threshold - 5 else None,
            title=ctx.texts("memory_limit", name=name),
            detail=ctx.texts("memory_limit_detail", used=size(used), limit=size(limit), percent=percent),
            recovered=ctx.texts("memory_limit_over", name=name),
            hold=120,
        )
    )


def forget(state: dict[str, Any], name: str) -> None:
    state["containers"].pop(name, None)
    state["logs"].pop(name, None)
    for kind in ("container", "loop", "health", "memlimit", "errors", "deaf", "token", "notoken"):
        drop(state, f"{kind}:{name}")
