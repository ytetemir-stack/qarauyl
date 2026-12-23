"""The watch itself: run the checks, say what changed, listen to the owner."""

import html
import logging
import math
import re
import socket
import time
import urllib.request
from collections.abc import Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from . import core
from .checks import Context, backups, bots, containers, host, logs
from .config import Config, ConfigError, Settings, parse_duration
from .docker_api import Docker, DockerError
from .redact import redact
from .state import load_state, save_state
from .telegram import Telegram, TelegramError, flush
from .texts import Texts, size

log = logging.getLogger(__name__)

HEARTBEAT_EVERY = 300
SLOW_CHECKS_EVERY = 300
AWAY_AFTER = 600
MAX_OUTBOX = 200


class Watchman:
    def __init__(self, config: Config, settings: Settings, clock: Callable[[], float] = time.time):
        self.config, self.settings, self.clock = config, settings, clock
        self.texts = Texts(config.language)
        self.docker = Docker(settings.docker_host)
        self.telegram = Telegram(settings.token, settings.telegram_api)
        self.state = load_state(settings.state_file)
        self.commands = True
        self._last: dict[str, float] = {}
        self._inspected: dict[str, dict[str, Any]] = {}
        self._secrets: set[str] = {settings.token} - {""}

    # --- one round ---

    def look(self) -> Context:
        """Run the checks that are due."""
        now = self.clock()
        ctx = Context(self.config, self.texts, self.state, now, self.clock)
        docker = core.Finding(
            key="docker:",
            subject="docker",
            ok=True,
            title=self.texts("docker_down"),
            detail=self.texts("docker_down_detail"),
            recovered=self.texts("docker_up"),
            hold=60,
        )
        ctx.findings.append(docker)
        try:
            containers.inspect_all(ctx, self.docker)
        except DockerError as error:
            log.warning("%s", error)
            docker.ok = False
        else:
            self._inspected = ctx.inspected
            self._secrets |= ctx.secrets
            self._guard("containers", containers.check, ctx, self.docker)
            if self.config.logs.enabled:
                self._guard("logs", logs.check, ctx, self.docker)
            if self.config.bot and self._due("bots", min(b.silent_for for b in self.config.bot) / 5, now):
                self._guard("bots", bots.check, ctx, self.settings.telegram_api)
        self._guard("host", host.check, ctx)
        if self._due("backups", SLOW_CHECKS_EVERY, now) or self._backup_in_doubt():
            self._guard("backups", backups.check, ctx, str(self.settings.state_file.parent))
        return ctx

    def _guard(self, name: str, check: Callable[..., None], *args: Any) -> None:
        """A bug or a surprise in one check must not blind the others."""
        try:
            check(*args)
        except Exception:
            log.exception("the %s check failed", name)

    def _backup_in_doubt(self) -> bool:
        """A copy looks bad but may still be being written: look again soon, before raising the alarm."""
        return any(key.startswith("backup") for key in self.state["pending"].keys() - self.state["incidents"].keys())

    def _due(self, name: str, every: float, now: float) -> bool:
        if now - self._last.get(name, float("-inf")) < every:
            return False
        self._last[name] = now
        return True

    def round(self) -> None:
        now = self.clock()
        first, last = not self.state["last_run"], self.state["last_run"]
        ctx = self.look()
        if first:
            names = ", ".join(sorted(self.state["containers"]))
            self._say(self.texts("hello", names=names) if names else self.texts("hello_none"))
        elif now - last > AWAY_AFTER:
            away = self.texts("was_away", time=self.texts.duration(now - last), start=self._at(last), end=self._at(now))
            self._say(away)
        self._report(ctx)
        self.state["last_run"] = now
        self.save()
        self._flush()
        if self.settings.heartbeat_url and self._due("heartbeat", HEARTBEAT_EVERY, now):
            self._beat()

    def _beat(self) -> None:
        """Tell an outside service that the watchman himself is alive."""
        try:
            urllib.request.urlopen(self.settings.heartbeat_url, timeout=10).close()
        except (OSError, ValueError) as error:
            log.warning("heartbeat not sent: %s", type(error).__name__)

    def save(self) -> None:
        try:
            save_state(self.settings.state_file, self.state)
        except OSError as error:
            # Most likely the disk is full, which is exactly when the message must still go out.
            log.error("cannot save state: %s", error)

    def _flush(self) -> None:
        before = len(self.state["outbox"])
        late = lambda created: "<i>" + html.escape(self.texts("delayed", time=self._at(created))) + "</i>"  # noqa: E731
        flush(self.state, self.telegram, self.settings.chat_id, late, self.clock())
        if len(self.state["outbox"]) != before:
            self.save()

    # --- messages ---

    def settle(self, ctx: Context) -> core.Changes:
        return core.reconcile(self.state, ctx.findings, ctx.now, self.config.remind_every)

    def _report(self, ctx: Context) -> None:
        changes = self.settle(ctx)
        if changes.opened:
            blocks = [self._block("🔴", item) for item in changes.opened]
            self._say("\n\n".join(blocks), keys=[item["key"] for item in changes.opened], raw=True, silent=False)
        by_message: dict[int | None, list[dict[str, Any]]] = {}
        for item in changes.closed:
            by_message.setdefault(item["message_id"], []).append(item)
        for message_id, items in by_message.items():
            lines = []
            for item in items:
                lasted = self.texts("lasted", time=self.texts.duration(item["closed"] - item["since"]))
                lines.append(f"🟢 <b>{html.escape(item['recovered'])}</b>\n{html.escape(lasted)}")
            self._say("\n\n".join(lines), raw=True, silent=False, reply_to=message_id)
        for item in changes.reminded:
            still = self.texts("still", time=self.texts.duration(ctx.now - item["since"]))
            self._say(f"{html.escape(still)}\n{self._block('🔴', item)}", raw=True, reply_to=item["message_id"])
        notices = [n for n in ctx.notices if not core.is_muted(self.state, n.subject, ctx.now)]
        if notices:
            blocks = [self._block("🟡", {"title": n.title, "detail": n.detail, "quote": n.quote}) for n in notices]
            self._say("\n\n".join(blocks), raw=True)

    def _block(self, icon: str, item: dict[str, Any]) -> str:
        parts = [f"{icon} <b>{html.escape(item['title'])}</b>"]
        if item["detail"]:
            parts.append(html.escape(self._clean(item["detail"].replace("{id}", str(item.get("id", ""))))))
        if item["quote"]:
            quote = self._clean(item["quote"])
            quote = quote if len(quote) <= 600 else quote[:600] + "…"
            parts.append(f"<pre>{html.escape(quote)}</pre>")
        return "\n".join(parts)

    def _clean(self, text: str) -> str:
        return redact(text, self._secrets)

    def _say(
        self,
        text: str,
        *,
        raw: bool = False,
        silent: bool = True,
        keys: list[str] | None = None,
        reply_to: int | None = None,
    ) -> None:
        text = text if raw else html.escape(text)
        if self.config.server_name:
            text = f"<i>{html.escape(self.config.server_name)}</i>\n{text}"
        for number, part in enumerate(split_message(text)):
            self.state["outbox"].append(
                {
                    "text": part,
                    "created": self.clock(),
                    "silent": silent,
                    "keys": (keys or []) if number == 0 else [],
                    "reply_to": reply_to,
                }
            )
        del self.state["outbox"][:-MAX_OUTBOX]

    def _at(self, when: float) -> str:
        moment = datetime.fromtimestamp(when, ZoneInfo(self.config.timezone))
        today = datetime.fromtimestamp(self.clock(), ZoneInfo(self.config.timezone)).date()
        return moment.strftime("%H:%M" if moment.date() == today else "%d.%m %H:%M")

    def status(self) -> str:
        texts, now, lines = self.texts, self.clock(), []
        incidents = sorted(self.state["incidents"].values(), key=lambda item: item["id"])
        if incidents:
            lines.append("🔴 " + texts("status_bad", count=len(incidents)))
            lines += [f"{item['id']}. {item['title']}, {texts.duration(now - item['since'])}" for item in incidents]
        else:
            lines.append("🟢 " + texts("status_good"))
        lines.append("")
        for name in sorted(self.state["containers"]):
            info = self._inspected.get(name)
            if info and info["State"]["Status"] == "running":
                up = now - logs.parse_stamp(info["State"]["StartedAt"])
                line = texts("status_line_ok", name=name, time=texts.duration(up))
            else:
                line = texts("status_line_bad", name=name, state=info["State"]["Status"] if info else "—")
            buckets = self.state["logs"].get(name, {}).get("buckets", {})
            count = sum(n for bucket, n in buckets.items() if (int(bucket) + 1) * logs.WINDOW > now - 86400)
            lines.append(line + (f", {texts('status_errors', count=count)}" if count else ""))
        lines.append("")
        free, total = host.read_memory()
        lines.append(texts("status_memory", free=size(free), total=size(total)))
        for path in self.config.host.disks:
            try:
                free, total = host.read_disk(path)
            except OSError as error:
                lines.append(f"{path}: {error.strerror}")
                continue
            lines.append(texts("status_disk", path=path, free=size(free), total=size(total)))
        for backup in self.config.backup:
            when = self.state["backups"].get(backup.name, {}).get("time")
            age = texts.duration(now - when) if when else ""
            key = "status_backup" if when else "status_backup_none"
            lines.append(texts(key, name=backup.name, age=age))
        muted = [name for name, until in self.state["muted"].items() if until > now]
        if muted:
            lines.append(texts("status_muted", names=", ".join(muted)))
        return "\n".join(lines)

    # --- commands ---

    def refuse_shared_token(self) -> None:
        """Reading updates with a watched bot's token would steal its messages and break it."""
        for name, info in self._all_environments():
            if any(line.partition("=")[2] == self.settings.token for line in info):
                self.commands = False
                self._say(self.texts("same_token", name=name))
                return

    def _all_environments(self) -> list[tuple[str, list[str]]]:
        try:
            result = []
            for item in self.docker.containers():
                info = self.docker.inspect(item["Id"])
                if not item["Id"].startswith(socket.gethostname()):
                    result.append((info["Name"].lstrip("/"), info["Config"].get("Env") or []))
            return result
        except DockerError:
            return []

    def listen(self, seconds: float) -> None:
        """Wait for the next round, answering the owner meanwhile."""
        until = self.clock() + seconds
        while (left := until - self.clock()) > 0:
            if not self.commands:
                time.sleep(left)
                return
            try:
                updates = self.telegram.call(
                    "getUpdates",
                    wait=left + 15,
                    offset=self.state["update_offset"],
                    allowed_updates=["message"],
                    timeout=math.ceil(left),
                )
            except TelegramError as error:
                log.warning("commands: %s", error)
                time.sleep(min(left, max(5, error.retry_after)))
                continue
            for update in updates:
                self.state["update_offset"] = update["update_id"] + 1
                self._on_message(update.get("message") or {})
            if updates:
                self._flush()
                self.save()

    def _on_message(self, message: dict[str, Any]) -> None:
        if message.get("chat", {}).get("id") != self.settings.chat_id:
            return
        if self.clock() - message.get("date", 0) > 600:
            return  # written while the watchman was away
        words = message.get("text", "").split()
        if not words or not words[0].startswith("/"):
            return
        command = words[0].partition("@")[0].lower()
        answers: dict[str, Callable[[list[str]], str]] = {
            "/status": lambda _: self.status(),
            "/mute": self._mute,
            "/unmute": self._unmute,
            "/accept": self._accept,
        }
        answer = answers.get(command)
        self._say(answer(words[1:]) if answer else self.texts("help"))

    def _subjects(self) -> list[str]:
        return ["all", *sorted(self.state["containers"]), *(b.name for b in self.config.backup), "disk", "memory"]

    def _mute(self, words: list[str]) -> str:
        example = next(iter(sorted(self.state["containers"])), "bot")
        if len(words) != 2:
            return self.texts("mute_usage", name=example)
        name, length = words
        if name not in self._subjects():
            return self.texts("unknown_name", name=name, names=", ".join(self._subjects()))
        try:
            until = self.clock() + parse_duration(length)
        except ConfigError:
            return self.texts("mute_usage", name=example)
        self.state["muted"][name] = until
        return self.texts("muted", name=name, time=self._at(until))

    def _unmute(self, words: list[str]) -> str:
        name = words[0] if words else "all"
        if name not in self._subjects():
            return self.texts("unknown_name", name=name, names=", ".join(self._subjects()))
        if name == "all":
            self.state["muted"].clear()
        self.state["muted"].pop(name, None)
        return self.texts("unmuted", name=name)

    def _accept(self, words: list[str]) -> str:
        if len(words) != 1 or not re.fullmatch(r"#?\d+", words[0]):
            return self.texts("accept_usage")
        number = int(words[0].lstrip("#"))
        incident = next((item for item in self.state["incidents"].values() if item["id"] == number), None)
        if not incident:
            return self.texts("accept_unknown")
        name, key = incident["subject"], incident["key"]
        gone = key.startswith("container:") and name not in self._inspected
        named = {*self.config.containers.include, *(bot.container for bot in self.config.bot)}
        if gone and name not in named:
            containers.forget(self.state, name)
        elif key.startswith("backupdata:") and backups.accept(self.state, name):
            core.drop(self.state, key)
        else:
            return self.texts("accept_no", name=name)
        return self.texts("accepted", name=name)


def split_message(text: str, limit: int = 4000) -> list[str]:
    """Cut between blocks; one block never comes near Telegram's limit of 4096."""
    parts = [""]
    for block in text.split("\n\n"):
        if parts[-1] and len(parts[-1]) + len(block) + 2 > limit:
            parts.append("")
        parts[-1] += ("\n\n" if parts[-1] else "") + block
    return parts
