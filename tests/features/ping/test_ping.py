import asyncio

from gurtbot.core.bot import GurtBot
from gurtbot.core.discovery import find_features


def test_ping_is_discovered_and_registered_for_servers_only() -> None:
    assert "gurtbot.features.ping" in find_features()
    bot = GurtBot()

    asyncio.run(bot.load_features())

    command = bot.tree.get_command("ping")
    assert command is not None
    payload = command.to_dict(bot.tree)
    assert payload["contexts"] == [0]
    assert payload["integration_types"] == [0]
