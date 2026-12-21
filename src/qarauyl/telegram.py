"""The Bot API over urllib, and a queue that survives an outage and a restart."""

import json
import logging
import urllib.error
import urllib.request
from typing import Any

log = logging.getLogger(__name__)


class TelegramError(Exception):
    def __init__(self, message: str, code: int = 0, retry_after: int = 0):
        super().__init__(message)
        self.code, self.retry_after = code, retry_after


class Telegram:
    def __init__(self, token: str, api: str):
        self._url = f"{api}/bot{token}"

    def call(self, method: str, wait: float = 15, **params: Any) -> Any:
        request = urllib.request.Request(
            f"{self._url}/{method}",
            data=json.dumps(params).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=wait) as response:
                return json.load(response)["result"]
        except urllib.error.HTTPError as error:
            try:
                answer = json.load(error)
            except ValueError:
                answer = {}
            retry_after = answer.get("parameters", {}).get("retry_after", 0)
            raise TelegramError(answer.get("description", error.reason), error.code, retry_after) from None
        except (OSError, ValueError, KeyError) as error:
            # Never chain or print the original: its text may contain the address with the token.
            raise TelegramError(f"no connection ({type(error).__name__})") from None


def flush(state: dict[str, Any], telegram: Telegram, chat_id: int, late: Any, now: float) -> None:
    """Send what is queued, oldest first. ``late(created)`` makes the line for a delayed message."""
    outbox = state["outbox"]
    while outbox:
        message = outbox[0]
        if message.get("not_before", 0) > now:
            return
        text = message["text"]
        if now - message["created"] > 120:
            text += "\n\n" + late(message["created"])
        params: dict[str, Any] = {"chat_id": chat_id, "disable_notification": message["silent"]}
        if message.get("reply_to"):
            params["reply_parameters"] = {"message_id": message["reply_to"], "allow_sending_without_reply": True}
        try:
            sent = telegram.call("sendMessage", text=text, parse_mode="HTML", **params)
        except TelegramError as error:
            log.warning("message not sent: %s", error)
            if error.retry_after:
                message["not_before"] = now + error.retry_after
            if error.code != 400:
                return  # no connection, rate limit, wrong token: keep it for later
            outbox.pop(0)  # Telegram will never take this one; the others must still get through
            continue
        outbox.pop(0)
        for key in message["keys"]:
            if key in state["incidents"]:
                state["incidents"][key]["message_id"] = sent["message_id"]
