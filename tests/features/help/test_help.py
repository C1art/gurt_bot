import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from gurtbot.core.bot import GurtBot
from gurtbot.features.help.cog import Help, build_help

EVERYONE = discord.Permissions.none()
ADMIN = discord.Permissions(administrator=True)


@pytest.fixture
def bot() -> GurtBot:
    async def load() -> GurtBot:
        bot = GurtBot()
        await bot.load_features()
        return bot

    return asyncio.run(load())


def fields(embed: discord.Embed) -> dict[str | None, str]:
    return {field.name: field.value or "" for field in embed.fields}


def test_commands_are_grouped_by_feature(bot: GurtBot) -> None:
    sections = fields(build_help(bot, EVERYONE))

    assert list(sections)[0] == "General"
    assert "`/help`" in sections["General"]
    assert "`/ping`\n-# Check that the bot is responding" in sections["General"]
    assert "`/quote top`\n-# Show who gets quoted the most" in sections["Quotes"]
    assert "**Save quote**\n-# Right-click or hold a message" in sections["Quotes"]


def test_required_and_optional_fields_are_shown(bot: GurtBot) -> None:
    sections = fields(build_help(bot, ADMIN))

    assert "`/quote add` `<person>` `<text>`\n" in sections["Quotes"]
    assert "`/quote random` `[person]`\n" in sections["Quotes"]
    assert "`/quote-admin limits` `[daily]` `[monthly]`\n" in sections["Quotes (admins)"]


def test_every_command_is_listed_for_admins(bot: GurtBot) -> None:
    text = "\n".join(fields(build_help(bot, ADMIN)).values())

    for command in bot.tree.walk_commands():
        if isinstance(command, discord.app_commands.Command):
            assert f"`/{command.qualified_name}`" in text


def test_admin_commands_are_only_listed_for_admins(bot: GurtBot) -> None:
    assert "/quote-admin delete" in fields(build_help(bot, ADMIN))["Quotes (admins)"]
    assert "quote-admin" not in str(fields(build_help(bot, EVERYONE)))


def test_commands_are_clickable_once_their_ids_are_known(bot: GurtBot) -> None:
    bot.command_ids = {"ping": 11, "quote": 22}

    sections = fields(build_help(bot, EVERYONE))

    assert "</ping:11>\n" in sections["General"]
    assert "</quote add:22> `<person>`" in sections["Quotes"]


def test_help_fits_in_one_embed_and_describes_every_command(bot: GurtBot) -> None:
    """If this fails because of the size, it's time to split the help into pages."""
    # As long as real IDs, because they count towards Discord's limits.
    bot.command_ids = {command.name: 10**18 for command in bot.tree.get_commands()}

    embed = build_help(bot, ADMIN)

    assert len(embed) <= 6000
    assert len(embed.fields) <= 25
    assert all(len(value) <= 1024 for value in fields(embed).values())
    # discord.py's placeholder for a missing description.
    assert "-# …" not in str(fields(embed))


def test_help_is_private(bot: GurtBot) -> None:
    send_message = AsyncMock()
    interaction = MagicMock(client=bot, permissions=EVERYONE)
    interaction.response.send_message = send_message
    cog = Help()
    # Any: the decorated command's callback takes the cog as its first argument.
    callback: Any = cog.help.callback

    asyncio.run(callback(cog, interaction))

    send_message.assert_awaited_once()
    assert send_message.await_args is not None
    assert send_message.await_args.kwargs["ephemeral"] is True
