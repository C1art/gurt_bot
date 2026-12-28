import asyncio
from collections.abc import Callable
from unittest.mock import MagicMock

import discord
import pytest
from discord import app_commands

from gurtbot.core.bot import GurtBot
from gurtbot.core.cogs import AdminCog, get_server


def test_admin_groups_are_hidden_and_check_even_if_a_server_shows_them_to_everyone(
    load_bot: Callable[[], GurtBot],
) -> None:
    bot = load_bot()
    groups = [command for command in bot.tree.get_commands() if command.name.endswith("-admin")]

    assert groups
    for group in groups:
        cog = bot.get_cog(group.name)
        assert isinstance(cog, AdminCog)
        assert group.default_permissions == discord.Permissions(administrator=True)
        anyone = MagicMock(permissions=discord.Permissions.none())
        with pytest.raises(app_commands.MissingPermissions):
            asyncio.run(cog.interaction_check(anyone))
        admin = MagicMock(permissions=discord.Permissions(administrator=True))
        assert asyncio.run(cog.interaction_check(admin))


def test_commands_for_servers_are_refused_elsewhere() -> None:
    with pytest.raises(app_commands.NoPrivateMessage):
        get_server(MagicMock(guild=None))
