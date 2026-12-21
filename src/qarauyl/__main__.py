"""Command line: run, check, test, backup."""

import argparse
import dataclasses
import logging
import os
import signal
import sys
import tempfile
from pathlib import Path

from . import __version__
from .app import Watchman
from .backup import BackupError, make_backup
from .config import ConfigError, load_config, load_settings
from .telegram import Telegram, TelegramError
from .texts import Texts


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="qarauyl", description="A small watchman for a server with Dockerised bots.")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("-c", "--config", type=Path, help="settings file (default: $QARAUYL_CONFIG, or none)")
    commands = parser.add_subparsers(dest="command", metavar="command")
    commands.add_parser("run", help="keep watch (default)")
    commands.add_parser("check", help="look once and print; exit code 1 if something is wrong")
    commands.add_parser("test", help="send a test message to Telegram")
    copy = commands.add_parser("backup", help="make a consistent copy of a live SQLite database")
    copy.add_argument("source", type=Path)
    copy.add_argument("folder", type=Path)
    copy.add_argument("--keep", type=int, default=14, help="how many copies to keep (default: 14)")
    options = parser.parse_args(arguments)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if options.command == "backup":
            if options.keep < 1:
                raise ConfigError("--keep must be at least 1")
            print(make_backup(options.source, options.folder, options.keep))
            return 0
        path = options.config or (Path(os.environ["QARAUYL_CONFIG"]) if os.environ.get("QARAUYL_CONFIG") else None)
        config = load_config(path)
        settings = load_settings(need_telegram=options.command != "check")
        if options.command == "check":
            with tempfile.TemporaryDirectory() as folder:
                watchman = Watchman(config, dataclasses.replace(settings, state_file=Path(folder) / "state.json"))
                return check(watchman)
        if options.command == "test":
            text = Texts(config.language)("test")
            Telegram(settings.token, settings.telegram_api).call("sendMessage", chat_id=settings.chat_id, text=text)
            return 0
        settings.state_file.parent.mkdir(parents=True, exist_ok=True)
        run(Watchman(config, settings))
    except (ConfigError, BackupError, TelegramError) as error:
        print(f"qarauyl: {error}", file=sys.stderr)
        return 2
    return 0


def check(watchman: Watchman) -> int:
    context = watchman.look()
    for finding in context.findings:
        finding.hold = 0
    watchman.settle(context)
    print(watchman.status())
    return 1 if watchman.state["incidents"] else 0


def run(watchman: Watchman) -> None:
    def stop(*_: object) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    try:
        watchman.refuse_shared_token()
        while True:
            watchman.round()
            watchman.listen(watchman.config.interval)
    except KeyboardInterrupt:
        pass
    finally:
        watchman.save()


if __name__ == "__main__":
    sys.exit(main())
