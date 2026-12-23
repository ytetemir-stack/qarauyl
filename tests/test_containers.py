def test_first_round_says_who_is_watched(world):
    world.docker.add("shop-bot")
    world.docker.add("one-off", policy="no")
    (hello,) = world.pass_time(30)
    assert "shop-bot" in hello and "one-off" not in hello
    assert world.pass_time(3600) == []


def test_down_is_reported_once_and_recovery_answers_it(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    world.docker.log("shop-bot", world.now, "ERROR db: database is locked")
    world.docker.crash("shop-bot", world.now + 1, code=1, restarted=False)
    (message,) = world.pass_time(600)
    assert "shop-bot is not running" in message and "code 1" in message and "database is locked" in message
    alert = world.telegram.sent[-1]
    assert alert["disable_notification"] is False

    world.docker.items["shop-bot"]["State"]["Status"] = "running"
    (message,) = world.pass_time(600)
    assert "running again" in message and "lasted" in message
    assert world.telegram.sent[-1]["reply_parameters"]["message_id"] == alert["message_id"]


def test_redeploy_is_not_an_incident(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    del world.docker.items["shop-bot"]
    assert world.pass_time(30) == []
    world.docker.add("shop-bot", id="shop-bot-id-2")
    assert world.pass_time(600) == []


def test_removed_container_can_be_accepted(world):
    world.docker.add("shop-bot")
    world.docker.add("old-bot")
    world.pass_time(60)
    del world.docker.items["old-bot"]
    (message,) = world.pass_time(300)
    assert "old-bot" in message and "/accept 1" in message
    assert "Accepted" in world.command("/accept 1")
    assert world.pass_time(3600) == []
    assert "old-bot" not in world.command("/status")


def test_named_container_is_missed_even_if_never_seen(world):
    world.config.containers.include = ["shop-bot"]
    messages = world.pass_time(300)
    assert any("shop-bot is not running" in message for message in messages)


def test_stopped_by_hand_is_told_apart(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    world.docker.stop("shop-bot", world.now + 1)
    (message,) = world.pass_time(300)
    assert "stopped by hand" in message
    world.docker.start("shop-bot", world.now + 1)
    world.pass_time(300)
    world.docker.crash("shop-bot", world.now + 1, restarted=False)
    (message,) = world.pass_time(300)
    assert "crashed with code 1" in message


def test_single_crash_is_a_silent_note(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    world.docker.crash("shop-bot", world.now + 1, code=137, oom=True)
    (message,) = world.pass_time(600)
    assert "crashed and restarted" in message and "lack of memory" in message
    assert world.telegram.sent[-1]["disable_notification"] is True


def test_crash_while_looking_keeps_its_reason(world, monkeypatch):
    world.docker.add("shop-bot")
    world.pass_time(60)
    inspect = world.docker.inspect

    def slow_inspect(key):
        """Docker answers only after it has cleaned up a container that died after the round began."""
        monkeypatch.setattr(world.docker, "inspect", inspect)
        world.now += 0.5
        world.docker.crash("shop-bot", world.now, code=137, oom=True)
        return inspect(key)

    monkeypatch.setattr(world.docker, "inspect", slow_inspect)
    (message,) = world.pass_time(600)
    assert "crashed and restarted" in message and "lack of memory" in message


def test_crash_loop_is_one_incident(world):
    world.docker.add("shop-bot")
    world.pass_time(60)
    messages = []
    for _ in range(20):
        world.docker.crash("shop-bot", world.now + 1)
        messages += world.pass_time(30)
    assert [("keeps crashing" in message) for message in messages] == [False, True]
    messages = world.pass_time(1200)
    assert len(messages) == 1 and "has stopped crashing" in messages[0]


def test_restarts_from_before_the_watch_are_not_news(world):
    world.docker.add("shop-bot")["RestartCount"] = 40
    assert len(world.pass_time(300)) == 1


def test_unhealthy(world):
    container = world.docker.add("web", health="starting")
    world.pass_time(60)
    container["State"]["Health"]["Status"] = "unhealthy"
    (message,) = world.pass_time(60)
    assert "fails its health check" in message and "connection refused" in message
    container["State"]["Health"]["Status"] = "healthy"
    assert len(world.pass_time(60)) == 1


def test_memory_limit(world):
    world.docker.add("shop-bot", memory=1000)
    world.docker.memory["shop-bot"] = 500
    world.pass_time(60)
    world.docker.memory["shop-bot"] = 930
    (message,) = world.pass_time(600)
    assert "memory limit" in message and "93%" in message


def test_docker_outage_is_one_message_not_one_per_container(world):
    for name in ("a", "b", "c"):
        world.docker.add(name)
    world.pass_time(60)
    world.docker.dead = True
    (message,) = world.pass_time(600)
    assert "Docker is not answering" in message
    world.docker.dead = False
    assert len(world.pass_time(300)) == 1


def test_several_containers_down_at_once_share_a_message(world):
    for name in ("a", "b"):
        world.docker.add(name)
    world.pass_time(60)
    for name in ("a", "b"):
        world.docker.crash(name, world.now + 1, restarted=False)
    (message,) = world.pass_time(300)
    assert "a is not running" in message and "b is not running" in message
