"""Stand-ins for Docker and Telegram. Run this file to get the fake Telegram as a server."""

import json
import sys
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from qarauyl.docker_api import DockerError

START = 1_800_000_000.0


def stamp(when: float) -> str:
    return datetime.fromtimestamp(when, UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "000Z"


class FakeDocker:
    def __init__(self):
        self.items: dict[str, dict] = {}
        self.lines: dict[str, list[tuple[str, str]]] = {}
        self.happened: list[dict] = []
        self.memory: dict[str, int] = {}
        self.dead = False

    def add(self, name, *, id=None, env=(), policy="unless-stopped", memory=0, health=None):
        state = {"Status": "running", "ExitCode": 0, "OOMKilled": False, "StartedAt": stamp(START - 3600)}
        if health:
            state["Health"] = {"Status": health, "Log": [{"Output": "connection refused"}]}
        self.items[name] = {
            "Id": id or f"{name}-id-1",
            "Name": f"/{name}",
            "RestartCount": 0,
            "State": state,
            "Config": {"Env": list(env)},
            "HostConfig": {"RestartPolicy": {"Name": policy}, "Memory": memory},
        }
        return self.items[name]

    def crash(self, name, now, code=1, oom=False, restarted=True):
        item = self.items[name]
        if oom:
            self._event(item, "oom", now)
        self._event(item, "die", now, exitCode=str(code))
        if restarted:
            item["RestartCount"] += 1
        else:
            item["State"].update(Status="exited", ExitCode=code, OOMKilled=oom)

    def start(self, name, now):
        self._event(self.items[name], "start", now)
        self.items[name]["State"].update(Status="running", ExitCode=0)

    def stop(self, name, now):
        item = self.items[name]
        self._event(item, "stop", now)  # real Docker sends these two in either order
        self._event(item, "die", now, exitCode="143")
        item["State"].update(Status="exited", ExitCode=143)

    def _event(self, item, action, now, **attributes):
        self.happened.append({"Action": action, "Actor": {"ID": item["Id"], "Attributes": attributes}, "time": now})

    def log(self, name, now, *texts):
        for number, text in enumerate(texts):
            self.lines.setdefault(name, []).append((stamp(now + number / 1000), text))

    # the interface of qarauyl.docker_api.Docker

    def _find(self, key):
        if self.dead:
            raise DockerError("no answer")
        for name, item in self.items.items():
            if item["Id"] == key:
                return name, item
        raise DockerError("no such container", 404)

    def containers(self):
        if self.dead:
            raise DockerError("no answer")
        return [{"Id": item["Id"], "Names": [f"/{name}"]} for name, item in self.items.items()]

    def inspect(self, key):
        return self._find(key)[1]

    def stats(self, key):
        return {"memory_stats": {"usage": self.memory.get(self._find(key)[0], 0) + 50, "stats": {"inactive_file": 50}}}

    def events(self, since, until):
        return [event for event in self.happened if since < event["time"] <= until]

    def logs(self, key, since=0, tail=5000):
        return [line for line in self.lines.get(self._find(key)[0], []) if line[0] >= stamp(since)][-tail:]


class FakeTelegram:
    """Speaks enough of the Bot API to test real HTTP: tokens, queues, errors, replies."""

    def __init__(self, port=0):
        self.sent: list[dict] = []
        self.updates: list[dict] = []
        self.waiting: dict[str, int] = {}  # token -> unread messages
        self.revoked: set[str] = set()
        self.fail_with: tuple[int, dict] | None = None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                _, token, method = self.path.split("/")
                params = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or "{}")
                code, answer = fake.answer(token.removeprefix("bot"), method, params)
                body = json.dumps(answer).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def answer(self, token, method, params):
        if token in self.revoked:
            return 401, {"ok": False, "error_code": 401, "description": "Unauthorized"}
        if method == "getWebhookInfo":
            return 200, {"ok": True, "result": {"url": "", "pending_update_count": self.waiting.get(token, 0)}}
        if method == "getUpdates":
            deadline = time.monotonic() + params.get("timeout", 0)
            while True:
                found = [u for u in self.updates if u["update_id"] >= params.get("offset", 0)]
                if found or time.monotonic() >= deadline:
                    return 200, {"ok": True, "result": found}
                time.sleep(0.05)
        if method == "fakeWaiting":  # these two are for scripts/e2e.py
            self.waiting[params["token"]] = params["count"]
            return 200, {"ok": True, "result": True}
        if method == "fakeWrite":
            self.write(params["text"], 42, time.time())
            return 200, {"ok": True, "result": True}
        if self.fail_with:
            return self.fail_with
        params["message_id"] = len(self.sent) + 1
        self.sent.append(params)
        if method == "sendMessage" and self.echo:
            reply = params.get("reply_parameters", {}).get("message_id")
            print(f"--- #{params['message_id']}" + (f" (reply to #{reply})" if reply else ""), flush=True)
            print(params["text"], flush=True)
        return 200, {"ok": True, "result": {"message_id": params["message_id"]}}

    echo = False

    def write(self, text, chat, date):
        number = len(self.updates) + 1
        self.updates.append({"update_id": number, "message": {"chat": {"id": chat}, "date": date, "text": text}})


if __name__ == "__main__":
    telegram = FakeTelegram(int(sys.argv[1]))
    telegram.echo = True
    print(f"fake Telegram on {telegram.url}", flush=True)
    threading.Event().wait()
