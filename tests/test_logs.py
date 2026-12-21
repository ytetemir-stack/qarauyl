from qarauyl.errors import find_errors

TRACEBACK = [
    "2026-12-21 10:00:00,123 ERROR bot: handler failed",
    "Traceback (most recent call last):",
    '  File "bot.py", line 10, in start',
    "    raise KeyError(user)",
    "KeyError: 395",
]


def numbered(*texts):
    return [(f"2026-12-21T10:00:00.{number:09}Z", text) for number, text in enumerate(texts)]


def errors(*texts):
    return [error.text for error in find_errors(numbered(*texts))[0]]


def kind(text):
    return find_errors(numbered(text))[0][0].fingerprint


def test_what_counts_as_an_error():
    assert errors("INFO started", "WARNING slow", "no error here", "errors: 0") == []
    assert len(errors("ERROR a", '{"level":"error","msg":"b"}', "level=fatal c", "panic: d", "[CRITICAL] e")) == 5


def test_traceback_is_one_error_with_its_header():
    assert errors(*TRACEBACK, "INFO next") == ["ERROR bot: handler failed → KeyError: 395"]


def test_chained_traceback_is_one_error():
    chained = [
        *TRACEBACK,
        "",
        "During handling of the above exception, another exception occurred:",
        "",
        "Traceback (most recent call last):",
        '  File "bot.py", line 12, in start',
        "ValueError: no user",
    ]
    assert errors("ERROR other", *chained) == ["ERROR other", "ERROR bot: handler failed → ValueError: no user"]


def test_unfinished_traceback_is_left_for_the_next_reading():
    found, unfinished = find_errors(numbered("ERROR first", "INFO x", *TRACEBACK[:3]))
    assert [error.text for error in found] == ["ERROR first"]
    assert unfinished.endswith("000000002Z")


def test_same_error_with_other_numbers_is_the_same_kind():
    first = "2026-12-21 10:00:00,123 ERROR api: user 15 got 'Анна' from https://a.kz/x?id=1 in 0.53s"
    second = "2026-12-22 11:30:09,001 ERROR api: user 7 got 'Олег' from https://a.kz/y in 12.1s"
    assert kind(first) == kind(second)
    assert kind(first) != kind("ERROR api: user 15 is blocked")


def test_known_errors_are_quiet_and_new_ones_are_not(world):
    world.docker.add("shop-bot")
    world.docker.log("shop-bot", world.now - 7200, "ERROR timeout after 3 s")
    world.pass_time(60)
    world.docker.log("shop-bot", world.now, "ERROR timeout after 9 s")
    assert world.pass_time(300) == []
    world.docker.log("shop-bot", world.now, *TRACEBACK)
    (message,) = world.pass_time(300)
    assert "New error in shop-bot" in message and "KeyError: 395" in message
    world.docker.log("shop-bot", world.now, *TRACEBACK)
    assert world.pass_time(300) == []


def test_flood_of_new_errors_does_not_flood_the_chat(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    messages = []
    for letter in "abcdefgh":
        world.docker.log("shop-bot", world.now, f"ERROR kind {letter}")
        messages += world.pass_time(30)
    messages += world.pass_time(600)
    assert len(messages) == 2 and "New errors in shop-bot: 7" in messages[1]


def test_spike_against_a_noisy_background(world):
    world.docker.add("shop-bot")
    for minute in range(0, 1440, 2):  # five errors in every ten minutes, all day long
        world.docker.log("shop-bot", world.now - 86400 + minute * 60, "ERROR timeout")
    world.pass_time(60)
    for _ in range(20):  # twice the usual: not worth a message
        world.docker.log("shop-bot", world.now, "ERROR timeout")
    assert world.pass_time(300) == []
    for _ in range(40):
        world.docker.log("shop-bot", world.now, "ERROR timeout")
    (message,) = world.pass_time(120)
    assert "far more errors than usual" in message and "usually up to 5" in message
    (message,) = world.pass_time(1200)
    assert "back to its usual" in message


def test_ignored_errors(world):
    world.config.logs.ignore = ["NetworkError"]
    world.docker.add("shop-bot")
    world.pass_time(60)
    world.docker.log("shop-bot", world.now, "ERROR telegram: NetworkError")
    assert world.pass_time(300) == []


def test_crash_and_its_error_are_one_message(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    world.docker.log("shop-bot", world.now, *TRACEBACK)
    world.docker.crash("shop-bot", world.now + 1)
    (message,) = world.pass_time(900)
    assert "crashed" in message and "KeyError" in message


def test_secrets_never_leave(world):
    token = "123456789:" + "A" * 35
    world.docker.add("shop-bot", env=["DB_PASSWORD=hunter2hunter2", "MODE=production"])
    world.pass_time(60)
    line = f"ERROR production https://api.telegram.org/bot{token}/x with hunter2hunter2 and api_key=zzzzzzzz"
    world.docker.log("shop-bot", world.now, line)
    (message,) = world.pass_time(60)
    assert "production" in message
    saved = (world.folder / "state.json").read_text()
    for secret in (token, "hunter2hunter2", "zzzzzzzz"):
        assert secret not in message and secret not in saved
