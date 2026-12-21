from pathlib import Path

import pytest
from fakes import START, FakeDocker, FakeTelegram

from qarauyl.app import Watchman
from qarauyl.checks import host
from qarauyl.config import Config, Settings

GB = 1024**3


class World:
    """A server with a watchman on it and a clock that moves when told to."""

    def __init__(self, folder: Path, telegram: FakeTelegram):
        self.now = START
        self.folder, self.telegram, self.docker = folder, telegram, FakeDocker()
        self.config = Config()
        self.config.host.disks = [str(folder)]
        self.watchman = self.start()

    def start(self) -> Watchman:
        settings = Settings("1:own", 42, "unix:///nowhere", self.telegram.url, "", self.folder / "state.json")
        self.watchman = Watchman(self.config, settings, clock=lambda: self.now)
        self.watchman.docker = self.docker
        return self.watchman

    def pass_time(self, seconds: float, step: float = 30) -> list[str]:
        """Let the watchman work for a while and return what it sent."""
        before = len(self.telegram.sent)
        end = self.now + seconds
        while self.now < end:
            self.now = min(end, self.now + step)
            self.watchman.round()
        return [message["text"] for message in self.telegram.sent[before:]]

    def command(self, text: str, chat: int = 42) -> str | None:
        before = len(self.telegram.sent)
        self.telegram.write(text, chat, self.now)
        for update in self.telegram.updates[-1:]:
            self.watchman._on_message(update["message"])
        self.watchman._flush()
        return self.telegram.sent[-1]["text"] if len(self.telegram.sent) > before else None


@pytest.fixture
def telegram():
    fake = FakeTelegram()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


@pytest.fixture
def world(tmp_path, telegram, monkeypatch):
    monkeypatch.setattr(host, "read_disk", lambda path: (50 * GB, 100 * GB))
    monkeypatch.setattr(host, "read_memory", lambda: (GB, 2 * GB))
    return World(tmp_path, telegram)
