"""Settings: a TOML file for what to watch, the environment for secrets."""

import dataclasses
import os
import re
import tomllib
import typing
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


class ConfigError(Exception):
    """The settings cannot be used; the message says what to fix."""


class Duration(float):
    """Seconds, written in the file as ``90s``, ``10m``, ``26h`` or ``7d``."""


def parse_duration(text: str) -> Duration:
    match = re.fullmatch(r"(\d+)\s*([smhd])", text.strip())
    if not match:
        raise ConfigError(f"bad duration {text!r}, write it like 90s, 10m, 26h or 7d")
    return Duration(int(match[1]) * UNITS[match[2]])


@dataclass
class Containers:
    include: list[str] = field(default_factory=list)  # empty: every container with a restart policy
    exclude: list[str] = field(default_factory=list)
    down_after: Duration = Duration(60)
    loop_restarts: int = 3
    loop_window: Duration = Duration(600)
    memory_percent: int = 90


@dataclass
class Logs:
    enabled: bool = True
    ignore: list[str] = field(default_factory=list)  # regular expressions
    spike_min: int = 10
    spike_factor: float = 5
    show_lines: bool = True


@dataclass
class Host:
    disks: list[str] = field(default_factory=lambda: ["/data"])
    disk_free_percent: int = 10
    memory_free_percent: int = 8


@dataclass
class Backup:
    name: str
    path: str  # glob
    max_age: Duration = Duration(26 * 3600)
    time: str = "mtime"
    not_empty: list[str] = field(default_factory=list)
    shrink_percent: int = 50


@dataclass
class Bot:
    container: str
    token_env: str = "BOT_TOKEN"
    silent_for: Duration = Duration(300)


@dataclass
class Config:
    language: str = "en"
    timezone: str = "UTC"
    server_name: str = ""
    interval: Duration = Duration(30)
    remind_every: Duration = Duration(12 * 3600)
    containers: Containers = field(default_factory=Containers)
    logs: Logs = field(default_factory=Logs)
    host: Host = field(default_factory=Host)
    backup: list[Backup] = field(default_factory=list)
    bot: list[Bot] = field(default_factory=list)


@dataclass
class Settings:
    """Everything that comes from the environment."""

    token: str
    chat_id: int
    docker_host: str
    telegram_api: str
    heartbeat_url: str
    state_file: Path


def _build(cls: type, data: Mapping[str, Any], where: str) -> Any:
    hints = typing.get_type_hints(cls)
    unknown = set(data) - set(hints)
    if unknown:
        raise ConfigError(f"{where}: unknown setting {', '.join(sorted(unknown))}")
    required = {
        f.name
        for f in dataclasses.fields(cls)
        if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
    }
    missing = required - set(data)
    if missing:
        raise ConfigError(f"{where}: missing {', '.join(sorted(missing))}")
    return cls(**{key: _convert(hints[key], value, f"{where}.{key}") for key, value in data.items()})


def _convert(kind: Any, value: Any, where: str) -> Any:
    if typing.get_origin(kind) is list:
        (item,) = typing.get_args(kind)
        if not isinstance(value, list):
            hint = f", write [[{where.split('.')[-1]}]]" if dataclasses.is_dataclass(item) else ""
            raise ConfigError(f"{where}: must be a list{hint}")
        return [_convert(item, element, f"{where}[{number}]") for number, element in enumerate(value, 1)]
    if dataclasses.is_dataclass(kind):
        if not isinstance(value, dict):
            raise ConfigError(f"{where}: must be a section")
        return _build(typing.cast(type, kind), value, where)
    if kind is Duration:
        if not isinstance(value, str):
            raise ConfigError(f"{where}: write a duration like 90s, 10m, 26h or 7d")
        return parse_duration(value)
    if kind is float and type(value) is int:
        return float(value)
    if type(value) is not kind:
        raise ConfigError(f"{where}: must be {kind.__name__}")
    return value


def load_config(path: Path | None) -> Config:
    if path is None:
        return Config()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error.strerror}") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: {error}") from error
    config: Config = _build(Config, data, path.name)
    if config.language not in ("en", "ru"):
        raise ConfigError("language must be en or ru")
    try:
        ZoneInfo(config.timezone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ConfigError(f"unknown timezone {config.timezone!r}") from error
    if config.interval < 5:
        raise ConfigError("interval must be at least 5s")
    for pattern in config.logs.ignore:
        try:
            re.compile(pattern)
        except re.error as error:
            raise ConfigError(f"logs.ignore: bad regular expression {pattern!r}: {error}") from error
    names = [backup.name for backup in config.backup]
    if len(names) != len(set(names)):
        raise ConfigError("backup names must be different")
    for backup in config.backup:
        if backup.time not in ("mtime", "ctime"):
            raise ConfigError(f"backup {backup.name}: time must be mtime or ctime")
    return config


def load_settings(env: Mapping[str, str] = os.environ, need_telegram: bool = True) -> Settings:
    token = env.get("QARAUYL_TOKEN", "").strip()
    if not token and (token_file := env.get("QARAUYL_TOKEN_FILE")):
        try:
            token = Path(token_file).read_text(encoding="utf-8").strip()
        except OSError as error:
            raise ConfigError(f"cannot read QARAUYL_TOKEN_FILE: {error.strerror}") from error
    chat = env.get("QARAUYL_CHAT_ID", "").strip()
    if need_telegram:
        if not re.fullmatch(r"\d+:[\w-]+", token):
            raise ConfigError("QARAUYL_TOKEN is missing or does not look like a token from @BotFather")
        if not re.fullmatch(r"-?\d+", chat):
            raise ConfigError("QARAUYL_CHAT_ID is missing or is not a number")
    return Settings(
        token=token,
        chat_id=int(chat) if re.fullmatch(r"-?\d+", chat) else 0,
        docker_host=env.get("DOCKER_HOST") or "unix:///var/run/docker.sock",
        telegram_api=(env.get("QARAUYL_TELEGRAM_API") or "https://api.telegram.org").rstrip("/"),
        heartbeat_url=env.get("QARAUYL_HEARTBEAT_URL", "").strip(),
        state_file=Path(env.get("QARAUYL_STATE") or "/data/state.json"),
    )
