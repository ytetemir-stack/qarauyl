# qarauyl

![qarauyl writes on Telegram when a bot in Docker breaks](docs/media/cover-en.jpg)

[Русская версия](README.ru.md)

A small watchman for a server that runs a few bots in Docker. It writes to you on Telegram when something breaks, and answers its own message when it is fixed. *Qarauyl* (қарауыл) is Kazakh for "sentry".

It exists for the failures that a green "Up 3 days" hides:

- **The bot is running but deaf.** Its loop has hung, the container is fine, and people get no answer. Telegram knows how many messages are waiting unread, so qarauyl asks Telegram.
- **The backup is there but empty.** The newest SQLite copy is opened, checked for damage, and its rows are counted and compared with the previous good copy.
- **An error nobody has seen before.** You do not write patterns in advance. Errors are grouped by kind, and you hear about a kind once, when it first appears.

And the ordinary things: stopped, removed, unhealthy and crash-looping containers, containers close to their memory limit, a sudden rise in the number of errors, disk, server memory, Docker itself.

```
🔴 shop-bot keeps crashing
3 restarts in 10 min. Docker killed it for lack of memory.

🟡 New error in shop-bot
Nothing like it in the log before.
ERROR:root:order failed, token ••• → KeyError: 'price'

🔴 The newest copy of shop is no good
shop.db opens, but table users is empty.

🟢 shop-bot is running again          ← a reply to the message about the crash
It lasted 14 min.
```

One container, no database, no web page, no open ports. Python standard library only. It takes 20–35 MB of memory and about 10 ms of processor time every 30 seconds.

## Demo

[![Watch the video (32 s)](docs/media/qarauyl-demo-en.gif)](docs/media/qarauyl-demo-en.mp4)

[Watch the video (32 s)](docs/media/qarauyl-demo-en.mp4)

<p>
  <a href="docs/media/alerts-en.jpg"><img src="docs/media/alerts-en.jpg" width="49%" alt="Alerts about a bot that does not answer and an empty backup"></a>
  <a href="docs/media/fixed-en.jpg"><img src="docs/media/fixed-en.jpg" width="49%" alt="Replies to the alerts after the problems are fixed"></a>
</p>

<sub>The messages were written by qarauyl itself, watching containers broken on purpose on a real Docker, with waiting times shortened in the settings. Telegram was a stand-in, the chat window is drawn, and some messages are left out. No real bots or tokens are shown. More screens: <a href="docs/media/ps-en.jpg">docker ps</a>, <a href="docs/media/status-en.jpg">/status</a>.</sub>

## Install

You need Docker with Compose, a **separate** bot from [@BotFather](https://t.me/BotFather) for the watchman, and your numeric Telegram id.

```bash
git clone https://github.com/ytetemir-stack/qarauyl && cd qarauyl
cp .env.example .env                       # put the token and your id here
cp qarauyl.example.toml qarauyl.toml       # remove the example [[backup]] and [[bot]] or put in your own
docker compose build
docker compose run --rm qarauyl check      # looks once and prints, sends nothing
docker compose run --rm qarauyl test       # sends one test message
docker compose up -d
```

Send your bot `/start` first, otherwise Telegram does not let it write to you.

With no settings at all it watches every container that has a restart policy (`--restart unless-stopped` and the like), because those are the ones meant to be alive. Everything else is described in [qarauyl.example.toml](qarauyl.example.toml).

## Commands

Only the chat from `QARAUYL_CHAT_ID` is answered. Use a private chat: in a group, any member could give commands.

| | |
|---|---|
| `/status` | containers, errors for the day, memory, disk, age of the copies |
| `/mute shop-bot 2h` | keep quiet about one thing, or `all`. If it is still broken afterwards, you will be told |
| `/unmute shop-bot` | stop keeping quiet |
| `/accept 3` | take a change as normal: you removed that container or deleted those rows yourself |

## Making the copies

Qarauyl checks copies; it can also make them. Plain `cp` of a database that is being written to may give a broken file, so this uses SQLite's own backup API:

```bash
mkdir -p ~/shop-bot/backups && chown 10001 ~/shop-bot/backups    # 10001: the user the bot runs as
docker run --rm --network none --user 10001 \
  -v ~/shop-bot/data:/live -v ~/shop-bot/backups:/copies \
  qarauyl backup /live/bot.db /copies --keep 14
```

Put the last command into cron once a day. It has to run as the owner of the database and refuses otherwise: as root it could leave files that the bot cannot open. Copies on the same disk do not help if the disk dies, so take them elsewhere too.

## How it decides

**Say it once.** A check reports a state, not an event. The engine opens an incident when a state has been bad for long enough, repeats it every 12 hours while it lasts, and closes it with a reply. A redeploy that takes under a minute is not an incident. Disk, memory and error rates have separate thresholds for opening and closing, so a value that hovers around the limit does not produce a stream of messages.

**What "usual" means for errors.** When a container is seen for the first time, the last day of its log is read silently. "Usual" is the number of errors per 10 minutes that it stays within 95% of the time over a week. A message comes at five times that, and never below 10 errors.

**What makes errors the same.** Numbers, ids, addresses and quoted values are dropped before comparing. A Python traceback, chained ones included, is a single error named by its last line.

**Deaf bots.** `getWebhookInfo` returns `pending_update_count` and, unlike `getUpdates`, does not take messages away from the bot. If messages have been waiting at every check for five minutes, the bot is not reading them. The token is taken from the container's own environment, so you do not write it down a second time.

**Telegram is down.** Messages wait in a queue on disk, survive a restart and arrive marked with the time of the event.

## Who watches the watchman

If the whole server goes down, nobody on it can tell you. Set `QARAUYL_HEARTBEAT_URL` to an address from [healthchecks.io](https://healthchecks.io) or a similar service: qarauyl calls it every 5 minutes, and the service raises the alarm when the calls stop. After a gap in its own work, qarauyl says from when to when it saw nothing.

## Security

- **Access to the Docker socket equals root on the server**, and mounting it as `:ro` does not change that. Qarauyl only ever sends `GET` requests (see [docker_api.py](src/qarauyl/docker_api.py), about a hundred lines), but if someone took over the container, they would have the socket. That is why it has no open ports and no dependencies, and runs on a read-only file system without capabilities other than reading files. You can also set `DOCKER_HOST=tcp://...` and put a filtering proxy in between, one that lets through `GET` for containers and events.
- **Logs are quoted in messages.** Tokens, API keys, passwords in addresses, and the values of container variables whose names look secret are masked first. Other private data that a bot writes to its log is not recognised; `show_lines = false` turns quoting off.
- **Never give it the token of a bot that is already running.** Two programs cannot read messages with one token. If it finds its own token in another container, it says so and stops taking commands.

## What it does not do

It does not restart anything, draw graphs, check websites or watch several servers from one place. Alternatives, judging by their documentation in December 2026:

- [Uptime Kuma](https://github.com/louislam/uptime-kuma): websites and ports from outside, status pages, containers up or down. A good companion: it can run on another machine and watch this one.
- [Dozzle](https://dozzle.dev/guide/alerts-and-webhooks): reading logs in a browser, alerts by rules you write for logs, metrics and Docker events.
- [LoggiFly](https://github.com/clemcer/loggifly): keywords and regular expressions in logs, can restart a container on a match.
- [Beszel](https://github.com/henrygd/beszel): history and graphs of processor, memory, disk and network for many servers.

I did not find one that opens database copies, notices a deaf bot, or reports new kinds of errors without rules written beforehand.

## Development

```bash
pip install -e .[dev]
pytest                    # a fake Docker, a fake Telegram over HTTP, and a clock that runs as fast as needed
ruff check . && mypy
python scripts/e2e.py     # real Docker: breaks small containers in nine ways and reads the messages, about 2 minutes
```

Not verified against the live Telegram servers yet: the tests use a stand-in for the Bot API.

## License

MIT
