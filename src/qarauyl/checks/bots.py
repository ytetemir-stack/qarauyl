"""Telegram bots that are up but deaf.

A hung bot keeps its container running, so Docker sees nothing wrong. Telegram does: messages
pile up unread. getWebhookInfo tells how many, and unlike getUpdates it does not take them away.
"""

from ..core import Finding
from ..telegram import Telegram, TelegramError
from . import Context


def token_of(env: list[str], name: str) -> str:
    return next((line[len(name) + 1 :] for line in env if line.startswith(f"{name}=")), "")


def check(ctx: Context, api: str) -> None:
    texts = ctx.texts
    for bot in ctx.config.bot:
        name = bot.container
        info = ctx.inspected.get(name)
        if not info or info["State"]["Status"] != "running":
            continue  # reported as a stopped container
        token = token_of(info["Config"].get("Env") or [], bot.token_env)
        ctx.findings.append(
            Finding(
                key=f"notoken:{name}",
                subject=name,
                ok=bool(token),
                title=texts("no_token", name=name),
                detail=texts("no_token_detail", variable=bot.token_env),
                recovered=texts("no_token_over", name=name),
            )
        )
        if not token:
            continue
        bad_token = Finding(
            key=f"token:{name}",
            subject=name,
            ok=True,
            title=texts("token_bad", name=name),
            detail=texts("token_bad_detail"),
            recovered=texts("token_good", name=name),
        )
        deaf = Finding(
            key=f"deaf:{name}",
            subject=name,
            ok=True,
            title=texts("deaf", name=name),
            recovered=texts("deaf_over", name=name),
            hold=bot.silent_for,
        )
        try:
            webhook = Telegram(token, api).call("getWebhookInfo")
        except TelegramError as error:
            if error.code in (401, 404):
                bad_token.ok = False
                ctx.findings.append(bad_token)
            continue
        waiting = webhook.get("pending_update_count", 0)
        deaf.ok = waiting == 0
        deaf.detail = texts("deaf_detail", count=waiting)
        if webhook.get("url") and webhook.get("last_error_message"):
            deaf.detail += " " + texts("deaf_webhook", error=webhook["last_error_message"])
        ctx.findings += [bad_token, deaf]
