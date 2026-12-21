"""``qarauyl backup``: a consistent copy of a live SQLite database.

Plain ``cp`` of a database that is being written to can produce a broken file. SQLite's own
backup API cannot: it copies page by page and starts over if the bot writes meanwhile.
"""

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path


class BackupError(Exception):
    pass


def make_backup(source: Path, folder: Path, keep: int) -> Path:
    if not source.is_file():
        raise BackupError(f"no such file: {source}")
    owner = source.stat().st_uid
    if os.geteuid() != owner:
        # As root we could leave -wal and -shm files that the bot itself cannot open.
        raise BackupError(f"run as the owner of the database (uid {owner}), for example docker run --user {owner}")
    target = folder / f"{source.stem}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}.db"
    temporary = target.with_suffix(".tmp")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        os.close(os.open(temporary, os.O_CREAT | os.O_WRONLY, 0o600))
        with (
            closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=rw", uri=True, timeout=30)) as live,
            closing(sqlite3.connect(temporary)) as copy,
        ):
            live.backup(copy, pages=256, sleep=0.05)
            copy.execute("PRAGMA journal_mode=DELETE")  # one file, no -wal next to it
        temporary.replace(target)
    except (OSError, sqlite3.Error) as error:
        temporary.unlink(missing_ok=True)
        raise BackupError(f"copy failed: {error}") from error
    for old in sorted(folder.glob(f"{source.stem}-????????-??????.db"))[:-keep]:
        old.unlink()
    return target
