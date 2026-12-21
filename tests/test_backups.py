import gzip
import os
import shutil
import sqlite3
from contextlib import closing

import pytest

from qarauyl.backup import BackupError, make_backup
from qarauyl.config import Backup, Duration


def make_db(path, users=100, wal=False):
    with closing(sqlite3.connect(path)) as db:
        if wal:
            db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)")
        db.executemany("INSERT INTO users (name) VALUES (?)", [("x" * 50,)] * users)
        db.commit()
    return path


@pytest.fixture
def copies(world):
    folder = world.folder / "copies"
    folder.mkdir()
    world.config.backup = [Backup("shop", f"{folder}/**/*", Duration(26 * 3600), not_empty=["users"])]

    def add(name="1.db", make=make_db, **options):
        path = folder / name
        path.parent.mkdir(exist_ok=True)
        make(path, **options)
        os.utime(path, (world.now, world.now))
        return path

    world.add_copy = add
    return world


def problems(world, seconds=900):
    return [message for message in world.pass_time(seconds) if "On watch" not in message]


def test_good_copy_is_quiet(copies):
    copies.add_copy("20261221/shop.db")
    assert problems(copies) == []
    assert "Copy of shop" in copies.command("/status")


def test_no_copies_and_old_copies(copies):
    (message,) = problems(copies)
    assert "No copies of shop" in message
    copies.add_copy()
    (message,) = problems(copies)
    assert "fresh copy again" in message
    messages = copies.pass_time(27 * 3600, step=300)
    assert len(messages) == 1 and "have stopped" in messages[0]


def test_empty_copy(copies):
    copies.add_copy(users=0)
    (message,) = problems(copies)
    assert "table users is empty" in message


def test_lost_rows_and_accept(copies):
    copies.add_copy()
    problems(copies)
    copies.add_copy("2.db", users=30)
    (message,) = problems(copies)
    assert "from 100 rows to 30" in message and "/accept 1" in message
    assert "Accepted" in copies.command("/accept 1")
    assert problems(copies) == []
    copies.add_copy("3.db", users=28)
    assert problems(copies) == []


def test_damaged_copy(copies):
    path = copies.add_copy(users=5000)
    data = bytearray(path.read_bytes())
    data[8192:20000] = b"\xff" * (20000 - 8192)
    path.write_bytes(data)
    os.utime(path, (copies.now, copies.now))
    (message,) = problems(copies)
    assert "damaged" in message


def test_not_a_database(copies):
    copies.add_copy(make=lambda path: path.write_text("disk full"))
    (message,) = problems(copies)
    assert "not a SQLite database" in message


def test_half_written_copy_gets_time_to_finish(copies):
    copies.add_copy()
    problems(copies)
    path = copies.add_copy("2.db", make=lambda path: path.write_bytes(b""))
    while "backupdata:shop" not in copies.watchman.state["pending"]:
        assert copies.pass_time(30) == []
    path.unlink()
    copies.add_copy("2.db")
    assert problems(copies) == []


def test_gzip_and_wal_copies(copies):
    def packed(path):
        make_db(path.with_suffix(".tmp"))
        path.write_bytes(gzip.compress(path.with_suffix(".tmp").read_bytes()))
        path.with_suffix(".tmp").unlink()

    copies.add_copy("1.db.gz", make=packed)
    assert problems(copies) == []

    def live(path):
        source = copies.folder / "live.db"
        make_db(source, wal=True)
        db = sqlite3.connect(source)
        db.execute("INSERT INTO users (name) VALUES ('in the log only')")
        db.commit()
        shutil.copyfile(source, path)
        shutil.copyfile(f"{source}-wal", f"{path}-wal")
        db.close()

    copies.add_copy("2.db", make=live)
    assert problems(copies) == []
    assert copies.watchman.state["backups"]["shop"]["rows"]["users"] == 101


def test_backup_command_copies_a_database_in_use(tmp_path):
    source = make_db(tmp_path / "bot.db", wal=True)
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("INSERT INTO users (name) VALUES ('not in the main file yet')")
        writer.commit()
        target = make_backup(source, tmp_path / "copies", keep=2)
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("SELECT count(*) FROM users").fetchone() == (101,)
    assert [path.name for path in target.parent.iterdir()] == [target.name]
    assert target.stat().st_mode & 0o777 == 0o600


def test_backup_command_keeps_the_newest(tmp_path):
    source, folder = make_db(tmp_path / "bot.db"), tmp_path / "copies"
    folder.mkdir()
    for day in range(1, 6):
        (folder / f"bot-2026010{day}-000000.db").touch()
    (folder / "notes.txt").touch()
    target = make_backup(source, folder, keep=2)
    assert sorted(path.name for path in folder.iterdir()) == ["bot-20260105-000000.db", target.name, "notes.txt"]


def test_backup_command_refuses_another_owner(tmp_path, monkeypatch):
    source = make_db(tmp_path / "bot.db")
    monkeypatch.setattr(os, "geteuid", lambda: source.stat().st_uid + 1)
    with pytest.raises(BackupError, match="--user"):
        make_backup(source, tmp_path / "copies", keep=2)
