from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

# The key in a command's extras for its title in the command list, if it isn't the feature's name.
HELP_TITLE = "help_title"


@app_commands.default_permissions(administrator=True)
class AdminCog(commands.GroupCog):
    """A group of commands that only administrators can see and use."""

    # The default permissions only hide the commands, and servers can override them.
    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        if not interaction.permissions.administrator:
            raise app_commands.MissingPermissions(["administrator"])
        return True


# Any: works for interactions from every client type.
def get_server(interaction: discord.Interaction[Any]) -> discord.Guild:
    if interaction.guild is None:
        raise app_commands.NoPrivateMessage
    return interaction.guild
