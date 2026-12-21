import time

import pytest
from conftest import GB

from qarauyl.app import split_message
from qarauyl.checks import host
from qarauyl.config import ConfigError, load_config, load_settings, parse_duration
from qarauyl.texts import TEXTS, Texts


def break_bot(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    world.docker.crash("shop-bot", world.now + 1, restarted=False)


def test_restart_of_the_watchman_repeats_nothing(world):
    break_bot(world)
    world.pass_time(300)
    world.start()
    assert world.pass_time(300) == []
    world.docker.items["shop-bot"]["State"]["Status"] = "running"
    (message,) = world.pass_time(60)
    assert "running again" in message
    assert world.telegram.sent[-1]["reply_parameters"]["message_id"] == 2


def test_absence_is_admitted(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    world.now += 7200
    world.start()
    (message,) = world.pass_time(30)
    assert "not running for 2 h" in message


def test_broken_state_file(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    (world.folder / "state.json").write_text("{")
    world.start()
    (message,) = world.pass_time(60)
    assert "On watch" in message and (world.folder / "state.broken").exists()


def test_messages_wait_out_an_outage(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    world.telegram.fail_with = 502, {"ok": False}
    world.docker.crash("shop-bot", world.now + 1, restarted=False)
    assert world.pass_time(600) == []
    world.start()
    world.telegram.fail_with = None
    (message,) = world.pass_time(30)
    assert "is not running" in message and "Delayed" in message


def test_rejected_message_does_not_block_the_queue(world):
    world.docker.add("shop-bot")
    world.telegram.fail_with = 400, {"ok": False, "description": "can't parse entities"}
    world.pass_time(30)
    world.telegram.fail_with = None
    world.docker.crash("shop-bot", world.now + 1, restarted=False)
    assert len(world.pass_time(300)) == 1


def test_reminder(world):
    break_bot(world)
    messages = world.pass_time(25 * 3600, step=300)
    assert len(messages) == 3 and "Still not fixed" in messages[1]


def test_mute_hides_and_then_tells(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    assert "Quiet about shop-bot" in world.command("/mute shop-bot 1h")
    world.docker.crash("shop-bot", world.now + 1, restarted=False)
    assert world.pass_time(3000) == []
    (message,) = world.pass_time(1200)
    assert "is not running" in message


def test_fixed_while_muted_stays_quiet(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    world.command("/mute all 1h")
    world.docker.crash("shop-bot", world.now + 1, restarted=False)
    world.pass_time(600)
    world.docker.items["shop-bot"]["State"]["Status"] = "running"
    assert world.pass_time(7200) == []


def test_commands(world):
    break_bot(world)
    world.pass_time(300)
    status = world.command("/status@some_bot")
    assert "Problems: 1" in status and "1. shop-bot is not running" in status
    assert "/mute" in world.command("/start")
    assert "do not know" in world.command("/mute nobody 1h")
    assert "/mute shop-bot 2h" in world.command("/mute shop-bot")
    assert "cannot be accepted" in world.command("/accept 1")
    assert "no open problem" in world.command("/accept 99")


def test_strangers_get_no_answer(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    assert world.command("/status", chat=666) is None


def test_listening_over_http(world):
    world.telegram.write("/status", 42, world.now)
    started = time.monotonic()
    world.watchman.clock = lambda: world.now + time.monotonic() - started
    world.watchman.listen(0.3)
    assert "All good" in world.telegram.sent[-1]["text"]
    assert world.watchman.state["update_offset"] == 2


def test_token_of_a_watched_bot_is_never_polled(world):
    world.docker.add("shop-bot", env=["ANY_NAME=1:own"])
    world.watchman.refuse_shared_token()
    assert not world.watchman.commands
    messages = world.pass_time(30)
    assert "token of shop-bot" in messages[0]


def test_one_failing_check_does_not_stop_the_rest(world, monkeypatch):
    def explode(path):
        raise RuntimeError

    monkeypatch.setattr(host, "read_disk", explode)
    break_bot(world)
    assert any("is not running" in message for message in world.pass_time(300))


def test_full_disk_does_not_silence_the_watch(world, monkeypatch):
    def no_space(*_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("qarauyl.app.save_state", no_space)
    monkeypatch.setattr(host, "read_disk", lambda path: (GB, 100 * GB))
    assert any("almost full" in message for message in world.pass_time(300))


def test_disk_and_memory_do_not_flap(world, monkeypatch):
    world.pass_time(60)
    free = {"now": 9.9}
    monkeypatch.setattr(host, "read_disk", lambda path: (free["now"] * GB, 100 * GB))
    assert len(world.pass_time(300)) == 1
    for value in (10.1, 9.9, 11, 9.8):
        free["now"] = value
        assert world.pass_time(300) == []
    free["now"] = 13
    assert len(world.pass_time(300)) == 1


def test_disk_forecast():
    day = 86400
    samples = [[hour * 3600, 100 - hour] for hour in range(49)]
    assert host.seconds_until_full(samples, 52) == pytest.approx(52 * 3600)
    assert host.seconds_until_full(samples[:10], 90) is None
    assert host.seconds_until_full([[0, 50], [2 * day, 60]], 60) is None


def test_real_host_readings():
    free, total = host.read_memory()
    assert 0 < free <= total
    free, total = host.read_disk("/")
    assert 0 <= free <= total


def test_durations():
    texts = Texts("en")
    values = {0: "0 s", 59: "59 s", 61: "1 min", 3600: "1 h", 3900: "1 h 5 min", 86700: "1 d", 90000: "1 d 1 h"}
    assert {seconds: texts.duration(seconds) for seconds in values} == values
    assert parse_duration("26h") == 26 * 3600
    with pytest.raises(ConfigError):
        parse_duration("soon")


def test_long_messages_are_split_between_blocks():
    parts = split_message("\n\n".join(["x" * 900] * 10))
    assert len(parts) == 3 and all(len(part) <= 4000 for part in parts)


def test_languages_match():
    import re

    def fields(text):
        return set(re.findall(r"{(\w+)}", text))

    assert TEXTS["en"].keys() == TEXTS["ru"].keys()
    for key in TEXTS["en"]:
        assert fields(TEXTS["en"][key]) == fields(TEXTS["ru"][key]), key


@pytest.mark.parametrize(
    ("text", "complaint"),
    [
        ("intervall = '30s'", "unknown setting intervall"),
        ("interval = 30", "write a duration"),
        ("interval = '1s'", "at least 5s"),
        ("language = 'kz'", "en or ru"),
        ("timezone = 'Astana'", "unknown timezone"),
        ("[[backup]]\nname = 'x'", "missing path"),
        ("[backup]\nname = 'x'", r"write \[\[backup\]\]"),
        ("[logs]\nignore = ['(']", "bad regular expression"),
        ("[containers]\nloop_restarts = true", "must be int"),
        ("oops", "qarauyl.toml"),
    ],
)
def test_config_mistakes_are_explained(tmp_path, text, complaint):
    path = tmp_path / "qarauyl.toml"
    path.write_text(text)
    with pytest.raises(ConfigError, match=complaint):
        load_config(path)


def test_example_config_is_valid():
    from pathlib import Path

    config = load_config(Path(__file__).parent.parent / "qarauyl.example.toml")
    assert config.backup and config.bot


def test_settings(tmp_path):
    (tmp_path / "token").write_text("5:abc\n")
    settings = load_settings({"QARAUYL_TOKEN_FILE": str(tmp_path / "token"), "QARAUYL_CHAT_ID": "42"})
    assert (settings.token, settings.chat_id) == ("5:abc", 42)
    with pytest.raises(ConfigError, match="QARAUYL_TOKEN"):
        load_settings({})
