import asyncio
import re
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import app_commands

from gurtbot.core.errors import UserError, describe_expected_error, handle_interaction_error


def make_interaction(*, responded: bool = False) -> MagicMock:
    interaction = MagicMock()
    interaction.command.qualified_name = "demo"
    interaction.guild_id = 111
    interaction.user.id = 222
    interaction.response.is_done.return_value = responded
    interaction.response.send_message = AsyncMock()
    interaction.followup.send = AsyncMock()
    return interaction


def invoke_error(original: Exception) -> app_commands.CommandInvokeError:
    command = MagicMock()
    command.name = "demo"
    return app_commands.CommandInvokeError(command, original)


def test_user_error_is_shown_privately_and_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    interaction = make_interaction()

    asyncio.run(handle_interaction_error(interaction, invoke_error(UserError("Pick a date."))))

    interaction.response.send_message.assert_awaited_once_with("Pick a date.", ephemeral=True)
    assert not caplog.records


def test_unexpected_error_shows_the_reference_that_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    interaction = make_interaction()

    asyncio.run(handle_interaction_error(interaction, invoke_error(ValueError("secret detail"))))

    call = interaction.response.send_message.await_args
    message = call.args[0]
    reference = re.search(r"`(\w+)`", message)
    assert reference is not None
    assert call.kwargs == {"ephemeral": True}
    assert "secret detail" not in message
    for expected in (reference[1], "demo", "111", "222", "ValueError: secret detail"):
        assert expected in caplog.text


@pytest.mark.parametrize(
    ("loading", "ephemeral", "deleted"),
    [(True, False, True), (True, True, False), (False, False, False)],
)
def test_only_a_public_thinking_message_is_removed(
    loading: bool, ephemeral: bool, deleted: bool
) -> None:
    interaction = make_interaction(responded=True)
    interaction.response.type = discord.InteractionResponseType.deferred_channel_message
    original = MagicMock(delete=AsyncMock())
    original.flags.loading = loading
    original.flags.ephemeral = ephemeral
    interaction.original_response = AsyncMock(return_value=original)

    asyncio.run(handle_interaction_error(interaction, UserError("Nope.")))

    assert original.delete.await_count == int(deleted)
    interaction.followup.send.assert_awaited_once_with("Nope.", ephemeral=True)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (app_commands.MissingPermissions(["manage_messages"]), "manage messages"),
        (app_commands.BotMissingPermissions(["ban_members"]), "ban members"),
        (app_commands.CommandOnCooldown(app_commands.Cooldown(1, 10), 4.2), "5 seconds"),
        (app_commands.CheckFailure(), "can't use this command"),
    ],
)
def test_check_failures_are_expected(error: Exception, expected: str) -> None:
    message = describe_expected_error(error)

    assert message is not None
    assert expected in message
