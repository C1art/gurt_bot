import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from gurtbot.core.errors import UserError
from gurtbot.core.views import TemporaryView


def test_button_errors_are_shown_privately() -> None:
    interaction = MagicMock()
    interaction.response.is_done.return_value = False
    interaction.response.send_message = AsyncMock()

    async def fail() -> None:
        view = TemporaryView(MagicMock(), timeout=60)
        await view.on_error(interaction, UserError("Not yours."), MagicMock())

    asyncio.run(fail())

    interaction.response.send_message.assert_awaited_once_with("Not yours.", ephemeral=True)


@pytest.mark.parametrize("deleted", [False, True])
def test_expired_buttons_are_removed_even_if_the_message_is_gone(
    deleted: bool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    gone = discord.NotFound(MagicMock(status=404), "Unknown Message") if deleted else None
    interaction = MagicMock(edit_original_response=AsyncMock(side_effect=gone))

    async def expire() -> None:
        await TemporaryView(interaction, timeout=60).on_timeout()

    asyncio.run(expire())

    interaction.edit_original_response.assert_awaited_once_with(view=None)
    assert ("Unknown Message" in caplog.text) is deleted
