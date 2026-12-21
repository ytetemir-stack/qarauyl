"""Database copies: is there a fresh one, does it open, and is the data still in it.

A copy script that has quietly been saving an empty database for a month looks healthy to
anything that only checks file dates. So the newest copy is opened and its rows are counted.
"""

import glob
import gzip
import os
import shutil
import sqlite3
import tempfile
import zlib
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from ..config import Backup
from ..core import Finding
from . import Context

FULL_CHECK_BELOW = 200 * 1024 * 1024


class BadCopy(Exception):
    def __init__(self, key: str, **values: object):
        super().__init__(key)
        self.key, self.values = key, values


def find_newest(backup: Backup) -> tuple[str, float] | None:
    """The newest matching file and its time."""
    found = []
    for path in glob.iglob(backup.path, recursive=True):
        if path.endswith(("-wal", "-shm", "-journal")):
            continue
        try:
            stat = os.stat(path)
        except OSError:
            continue
        if os.path.isfile(path):
            found.append((getattr(stat, f"st_{backup.time}"), path))
    if not found:
        return None
    when, path = max(found)
    return path, when


def count_rows(path: str, scratch: str) -> dict[str, int]:
    """Check the copy and return the number of rows in each table."""
    file = Path(path).name
    try:
        with tempfile.TemporaryDirectory(dir=scratch, prefix="copy-") as folder:
            target, immutable = path, "&immutable=1"
            if path.endswith(".gz"):
                target = os.path.join(folder, "copy.db")
                with gzip.open(path) as packed, open(target, "wb") as unpacked:
                    shutil.copyfileobj(packed, unpacked)
            elif os.path.exists(path + "-wal") and os.path.getsize(path + "-wal"):
                # Copied together with a write-ahead log: SQLite needs both, and a writable folder.
                target, immutable = os.path.join(folder, "copy.db"), ""
                shutil.copyfile(path, target)
                shutil.copyfile(path + "-wal", target + "-wal")
            with open(target, "rb") as database:
                if database.read(16) != b"SQLite format 3\0":
                    raise BadCopy("backup_not_sqlite", file=file)
            mode = "mode=ro" if immutable else "mode=rw"
            with closing(sqlite3.connect(f"file:{quote(target)}?{mode}{immutable}", uri=True)) as db:
                pragma = "integrity_check" if os.path.getsize(target) < FULL_CHECK_BELOW else "quick_check"
                (verdict,) = db.execute(f"PRAGMA {pragma}(1)").fetchone()
                if verdict != "ok":
                    raise BadCopy("backup_damaged", file=file, error=" ".join(verdict.split())[:200])
                tables = db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                    " AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' AND sql NOT LIKE 'CREATE VIRTUAL%'"
                ).fetchall()
                rows = {}
                for (table,) in tables:
                    escaped = table.replace('"', '""')
                    (rows[table],) = db.execute(f'SELECT count(*) FROM "{escaped}"').fetchone()
                return rows
    except sqlite3.DatabaseError as error:
        raise BadCopy("backup_damaged", file=file, error=error) from error
    except (OSError, EOFError, zlib.error) as error:
        reason = getattr(error, "strerror", None) or error
        raise BadCopy("backup_unreadable", file=file, error=reason) from error


def judge(backup: Backup, rows: dict[str, int], before: dict[str, int], file: str) -> None:
    """Compare the rows with the settings and with the last good copy."""
    for table in backup.not_empty:
        if table not in rows:
            raise BadCopy("backup_no_table", file=file, table=table)
        if not rows[table]:
            raise BadCopy("backup_empty", file=file, table=table)
    for table, count in before.items():
        now = rows.get(table, 0)
        # Small tables shrink for ordinary reasons; losing every row of one that had ten does not count as such.
        if count >= 10 and now <= count * (1 - backup.shrink_percent / 100):
            raise BadCopy("backup_shrunk", file=file, table=table, before=count, after=now)


def check(ctx: Context, scratch: str) -> None:
    for backup in ctx.config.backup:
        _check_one(ctx, backup, scratch)


def _check_one(ctx: Context, backup: Backup, scratch: str) -> None:
    texts, name = ctx.texts, backup.name
    record = ctx.state["backups"].setdefault(name, {"seen": None, "rows": {}, "time": None})
    fresh = Finding(f"backup:{name}", name, True, recovered=texts("backup_fresh", name=name))
    ctx.findings.append(fresh)
    newest = find_newest(backup)
    record["time"] = newest[1] if newest else None
    if not newest:
        fresh.ok = False
        fresh.title = texts("backup_none", name=name)
        fresh.detail = texts("backup_none_detail", path=backup.path)
        return
    path, when = newest
    if ctx.now - when > backup.max_age:
        fresh.ok = False
        fresh.title = texts("backup_old", name=name)
        fresh.detail = texts(
            "backup_old_detail",
            file=Path(path).name,
            age=texts.duration(ctx.now - when),
            limit=texts.duration(backup.max_age),
        )

    stat = os.stat(path)
    identity = [path, stat.st_mtime, stat.st_size]
    content = Finding(f"backupdata:{name}", name, True, recovered=texts("backup_good", name=name))
    ctx.findings.append(content)
    if record["seen"] == identity:
        return  # this very file was fine
    try:
        rows = count_rows(path, scratch)
        # Kept for /accept: the owner may say that the loss was intended.
        record["candidate"] = {"seen": identity, "rows": rows}
        judge(backup, rows, record["rows"], Path(path).name)
    except BadCopy as problem:
        if problem.key != "backup_shrunk":
            record.pop("candidate", None)
        content.ok = False
        content.title = texts("backup_bad", name=name)
        content.detail = texts(problem.key, **problem.values)
        content.hold = 120  # it may still be being written
        return
    record.pop("candidate", None)
    record["seen"], record["rows"] = identity, rows


def accept(ctx_state: dict[str, dict[str, dict[str, object]]], name: str) -> bool:
    """Take the shrunken copy as the new normal."""
    record = ctx_state["backups"].get(name, {})
    candidate = record.pop("candidate", None)
    if not isinstance(candidate, dict):
        return False
    record.update(candidate)
    return True
