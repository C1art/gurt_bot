import asyncio
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from gurtbot.features.chat.presence_cog import GurtPresence


class Setup:
    def __init__(self, *, is_on: bool = True, is_online: bool = False) -> None:
        self.change = AsyncMock()
        self.is_online = AsyncMock(return_value=is_online)
        self.cog = GurtPresence(
            MagicMock(guilds=[MagicMock(id=10)], change_presence=self.change),
            MagicMock(is_on=AsyncMock(return_value=is_on)),
            MagicMock(is_online_anywhere=self.is_online),
        )

    def update(self) -> None:
        asyncio.run(self.cog.show_status())

    def get_shown(self) -> list[discord.Status]:
        return [call.kwargs["status"] for call in self.change.await_args_list]


@pytest.mark.parametrize(
    ("is_on", "is_online", "status"),
    [
        (True, True, discord.Status.online),
        (True, False, discord.Status.idle),
        # The other features still work.
        (False, False, discord.Status.online),
    ],
)
def test_status_shows_whether_gurt_is_online(
    is_on: bool, is_online: bool, status: discord.Status
) -> None:
    setup = Setup(is_on=is_on, is_online=is_online)
    setup.update()

    assert setup.get_shown() == [status]


def test_status_is_only_sent_when_it_changes() -> None:
    setup = Setup()
    setup.update()
    setup.update()
    setup.is_online.return_value = True
    setup.update()

    assert setup.get_shown() == [discord.Status.idle, discord.Status.online]


@pytest.mark.parametrize("is_resumed", [True, False])
def test_status_is_sent_again_after_reconnecting(is_resumed: bool) -> None:
    setup = Setup()

    async def reconnect() -> None:
        await (setup.cog.on_resumed() if is_resumed else setup.cog.on_ready())
        await setup.cog.cog_unload()

    setup.update()
    asyncio.run(reconnect())
    setup.update()

    assert setup.get_shown() == [discord.Status.idle, discord.Status.idle]


@pytest.mark.parametrize("error", [ConnectionResetError(), RuntimeError("database is down")])
def test_failed_update_is_tried_again(error: Exception) -> None:
    setup = Setup()
    setup.change.side_effect = [error, None]
    setup.update()
    setup.update()

    assert setup.change.await_count == 2
