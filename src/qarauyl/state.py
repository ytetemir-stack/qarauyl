"""What the watchman remembers between runs: one JSON file, replaced atomically."""

import json
import logging
import os
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def new_state() -> dict[str, Any]:
    return {
        "last_run": 0,
        "events_until": 0,
        "counter": 0,
        "update_offset": 0,
        "incidents": {},
        "pending": {},
        "muted": {},
        "outbox": [],
        "containers": {},
        "logs": {},
        "disks": {},
        "backups": {},
    }


def load_state(path: Path) -> dict[str, Any]:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            raise ValueError("not an object")
    except FileNotFoundError:
        return new_state()
    except ValueError as error:
        # A broken file must not stop the watch. Keep it aside for a look.
        path.replace(path.with_suffix(".broken"))
        log.error("state file is broken, starting afresh: %s", error)
        return new_state()
    return new_state() | saved


def save_state(path: Path, state: dict[str, Any]) -> None:
    temporary = path.with_suffix(".tmp")
    with open(temporary, "w", encoding="utf-8") as file:
        os.chmod(temporary, 0o600)  # it quotes other programs' logs
        json.dump(state, file, ensure_ascii=False, separators=(",", ":"))
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)
