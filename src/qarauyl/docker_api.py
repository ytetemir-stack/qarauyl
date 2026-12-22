"""The few read-only Docker Engine API calls the watchman needs.

Every request is a GET. The official SDK would add a dozen packages for the same six calls.
"""

import http.client
import json
import socket
import struct
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

MAX_LOG_BYTES = 16 * 1024 * 1024


class DockerError(Exception):
    """Docker did not answer, or answered with an error."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


class Docker:
    def __init__(self, host: str = "unix:///var/run/docker.sock", timeout: float = 10):
        self._url = urlsplit(host)
        if self._url.scheme not in ("unix", "tcp", "http"):
            raise ValueError(f"unsupported Docker host: {host}")
        self._timeout = timeout

    def _connect(self) -> http.client.HTTPConnection:
        if self._url.scheme == "unix":
            return _UnixConnection(self._url.path, self._timeout)
        return http.client.HTTPConnection(self._url.hostname or "localhost", self._url.port or 2375, self._timeout)

    def _get(self, path: str, limit: int | None = None, **params: Any) -> bytes:
        """Return the body, at most ``limit`` bytes of it."""
        conn = self._connect()
        try:
            conn.request("GET", f"{path}?{urlencode(params)}" if params else path)
            response = conn.getresponse()
            body = response.read(limit) if limit else response.read()
            if response.status >= 400:
                raise DockerError(f"{path}: HTTP {response.status} {body[:200]!r}", response.status)
            return body
        except (OSError, http.client.HTTPException) as error:
            raise DockerError(f"{path}: {error or type(error).__name__}") from error
        finally:
            conn.close()

    def _json(self, path: str, **params: Any) -> Any:
        return json.loads(self._get(path, **params))

    def containers(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = self._json("/containers/json", all="1")
        return result

    def inspect(self, container: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json(f"/containers/{quote(container)}/json")
        return result

    def stats(self, container: str) -> dict[str, Any]:
        result: dict[str, Any] = self._json(
            f"/containers/{quote(container)}/stats", stream="false", **{"one-shot": "true"}
        )
        return result

    def events(self, since: float, until: float) -> list[dict[str, Any]]:
        """Container starts, deaths and manual stops between two moments (Docker keeps the last 256 events)."""
        filters = json.dumps({"type": ["container"], "event": ["start", "die", "oom", "stop"]})
        body = self._get("/events", since=f"{since:.9f}", until=f"{until:.9f}", filters=filters)
        return [json.loads(line) for line in body.splitlines() if line.strip()]

    def logs(self, container: str, since: float = 0, tail: int = 5000) -> list[tuple[str, str]]:
        """The last lines as ``(timestamp, text)``, oldest first.

        ``tail`` matters: without it Docker reads the whole log file from the start each time.
        """
        body = self._get(
            f"/containers/{quote(container)}/logs",
            limit=MAX_LOG_BYTES,
            stdout="1",
            stderr="1",
            timestamps="1",
            since=f"{since:.9f}",
            tail=str(tail),
        )
        # A container with a terminal has a plain log. With timestamps on it starts with a digit, never with \x01.
        chunks = _demultiplex(body) if _is_multiplexed(body) else [body]
        lines = []
        for raw in b"".join(chunks).decode("utf-8", "replace").splitlines():
            stamp, _, text = raw.partition(" ")
            if len(stamp) >= 20 and stamp[4] == "-" and stamp[10] == "T":
                lines.append((stamp, text))
        lines.sort(key=lambda line: line[0])
        return lines


def _is_multiplexed(body: bytes) -> bool:
    return len(body) >= 8 and body[0] in (0, 1, 2) and body[1:4] == b"\0\0\0"


def _demultiplex(body: bytes) -> Iterator[bytes]:
    """Split Docker's stream format: 1 byte of stream type, 3 zeros, 4 bytes of length, payload."""
    position = 0
    while position + 8 <= len(body):
        (size,) = struct.unpack(">I", body[position + 4 : position + 8])
        payload = body[position + 8 : position + 8 + size]
        yield payload if payload.endswith(b"\n") else payload + b"\n"
        position += 8 + size
