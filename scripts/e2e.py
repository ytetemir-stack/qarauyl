"""End-to-end check on real Docker: start small containers, break them, read what the watchman wrote.

Needs only Docker and Python 3.11+. Takes a bit over two minutes; touches only containers named qe2e-*.
"""

import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMAGE, NETWORK = "qe2e-qarauyl", "qe2e-net"
TOKEN = "7000000001:" + "S" * 35

CONFIG = """
language = "{language}"
interval = "5s"
[containers]
include = ["qe2e-*"]
exclude = ["qe2e-telegram", "qe2e-watch"]
down_after = "10s"
loop_window = "40s"
[[backup]]
name = "shop"
path = "/backups/*.db"
not_empty = ["users"]
[[bot]]
container = "qe2e-deaf"
silent_for = "15s"
"""

STEADY = "import time; print('INFO started', flush=True); time.sleep(3600)"
NOISY = f"""
import logging, time
time.sleep(25)
try:
    {{}}['price']
except KeyError:
    logging.exception('order failed, token {TOKEN}')
time.sleep(3600)
"""
HUNGRY = "import time; time.sleep(20); data = bytearray(200 * 1024 * 1024); time.sleep(3600)"


def docker(*arguments: str, check: bool = True) -> str:
    result = subprocess.run(["docker", *arguments], capture_output=True, text=True)
    if check and result.returncode:
        sys.exit(f"docker {' '.join(arguments)}\n{result.stderr}")
    return result.stdout + result.stderr


def start(name: str, code: str, *options: str) -> None:
    common = ["-d", "--name", f"qe2e-{name}", "--restart", "unless-stopped", "--stop-timeout", "1"]
    docker("run", *common, *options, "--entrypoint", "/usr/bin/python3", IMAGE, "-u", "-c", code)


def clean() -> None:
    names = docker("ps", "-aq", "--filter", "name=^/qe2e-").split()
    if names:
        docker("rm", "-f", *names)
    docker("network", "rm", NETWORK, check=False)
    docker("volume", "rm", "qe2e-data", check=False)


def make_copy(path: Path, users: int) -> None:
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE users (id INTEGER)")
    db.executemany("INSERT INTO users VALUES (?)", [(number,) for number in range(users)])
    db.commit()
    db.close()


def main() -> int:
    language = sys.argv[1] if len(sys.argv) > 1 else "en"
    clean()
    docker("build", "-q", "-t", IMAGE, str(ROOT))
    docker("network", "create", NETWORK)
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        (folder / "qarauyl.toml").write_text(CONFIG.format(language=language))
        (folder / "copies").mkdir()
        make_copy(folder / "copies" / "shop.db", users=0)
        try:
            docker(
                *("run", "-d", "--name", "qe2e-telegram", "--network", NETWORK),
                *("-v", f"{ROOT / 'tests'}:/tests:ro", "--entrypoint", "/usr/bin/python3", IMAGE),
                *("/tests/fakes.py", "8081"),
            )
            start("steady", STEADY)
            start("noisy", NOISY)
            start("hungry", HUNGRY, "--memory", "64m", "--memory-swap", "64m")
            start("loop", "import time; time.sleep(18); raise SystemExit('ERROR no database')")
            start("deaf", STEADY, "-e", f"BOT_TOKEN={TOKEN}")
            docker(
                *("run", "-d", "--name", "qe2e-watch", "--network", NETWORK, "--read-only", "--tmpfs", "/tmp"),
                *("--cap-drop", "ALL", "--cap-add", "DAC_READ_SEARCH", "--security-opt", "no-new-privileges"),
                *("--memory", "128m", "-v", "/var/run/docker.sock:/var/run/docker.sock:ro"),
                *("-v", f"{folder}/qarauyl.toml:/etc/qarauyl.toml:ro", "-v", f"{folder}/copies:/backups:ro"),
                *("-v", "qe2e-data:/data", "-e", "QARAUYL_CONFIG=/etc/qarauyl.toml", "-e", "QARAUYL_TOKEN=1:own"),
                *("-e", "QARAUYL_CHAT_ID=42", "-e", "QARAUYL_TELEGRAM_API=http://qe2e-telegram:8081", IMAGE),
            )
            time.sleep(12)
            control("fakeWaiting", token=TOKEN, count=3)
            docker("stop", "qe2e-steady")
            time.sleep(20)
            docker("start", "qe2e-steady")
            time.sleep(90)
            control("fakeWrite", text="/status")
            time.sleep(8)
            print(docker("stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}} {{.CPUPerc}}", "qe2e-watch"))
            messages = docker("logs", "qe2e-telegram")
            watch = docker("logs", "qe2e-watch")
        finally:
            clean()
    print(messages)
    print(watch)
    return judge(messages, watch) if language == "en" else 0


def control(method: str, **params: object) -> None:
    """Tell the fake Telegram what to pretend."""
    code = (
        "import sys, urllib.request as r; r.urlopen('http://127.0.0.1:8081/bot0/' + sys.argv[1], sys.argv[2].encode())"
    )
    docker("exec", "qe2e-telegram", "/usr/bin/python3", "-c", code, method, json.dumps(params))


def judge(messages: str, watch: str) -> int:
    expected = {
        "greeting": r"On watch\. Containers: .*qe2e-steady",
        "stopped by hand": r"qe2e-steady is not running.*\n.*stopped by hand",
        "recovery as a reply": r"\(reply to #\d+\)\n🟢 <b>qe2e-steady is running again",
        "new error": r"New error in qe2e-noisy[\s\S]*?KeyError: &#x27;price",
        "out of memory": r"qe2e-hungry.*\n.*lack of memory",
        "crash loop": r"qe2e-loop keeps crashing.*\n.*[\s\S]*?no database",
        "deaf bot": r"qe2e-deaf is running but not answering",
        "empty copy": r"shop is no good.*\n.*table users is empty",
        "status": r"Problems: \d",
    }
    failed = [name for name, pattern in expected.items() if not re.search(pattern, messages)]
    if TOKEN in messages or TOKEN in watch:
        failed.append("a token leaked")
    if "Traceback" in watch:
        failed.append("a check failed inside")
    print("FAILED: " + ", ".join(failed) if failed else f"OK: {len(expected)} scenarios")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
