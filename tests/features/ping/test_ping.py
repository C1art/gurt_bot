from collections.abc import Callable

from gurtbot.core.bot import GurtBot
from gurtbot.core.discovery import find_features


def test_ping_is_discovered_and_registered_for_servers_only(
    load_bot: Callable[[], GurtBot],
) -> None:
    assert "gurtbot.features.ping" in find_features()
    bot = load_bot()

    command = bot.tree.get_command("ping")
    assert command is not None
    payload = command.to_dict(bot.tree)
    assert payload["contexts"] == [0]
    assert payload["integration_types"] == [0]
