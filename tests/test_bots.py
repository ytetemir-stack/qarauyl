import pytest

from qarauyl.config import Bot


@pytest.fixture
def bot(world):
    world.docker.add("shop-bot", env=["BOT_TOKEN=7:shop"])
    world.config.bot = [Bot("shop-bot")]
    world.pass_time(60)
    return world


def test_deaf_bot(bot):
    bot.telegram.waiting["7:shop"] = 4
    (message,) = bot.pass_time(900)
    assert "not answering people" in message and "4" in message
    bot.telegram.waiting["7:shop"] = 0
    (message,) = bot.pass_time(120)
    assert "reading messages again" in message


def test_message_in_flight_is_fine(bot):
    for _ in range(5):
        bot.telegram.waiting["7:shop"] = 1
        assert bot.pass_time(120) == []
        bot.telegram.waiting["7:shop"] = 0
        assert bot.pass_time(120) == []


def test_revoked_token(bot):
    bot.telegram.revoked.add("7:shop")
    (message,) = bot.pass_time(300)
    assert "rejects the token" in message


def test_stopped_bot_is_not_also_deaf(bot):
    bot.telegram.waiting["7:shop"] = 4
    bot.docker.crash("shop-bot", bot.now + 1, restarted=False)
    (message,) = bot.pass_time(900)
    assert "is not running" in message


def test_mistakes_in_settings_are_not_silent(bot):
    bot.config.bot = [Bot("shop-bot", token_env="TOKEN"), Bot("shpo-bot")]
    messages = "".join(bot.pass_time(300))
    assert "no variable TOKEN" in messages and "shpo-bot is not running" in messages
