from collections.abc import Iterator
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from gurtbot.core.bot import GurtBot
from gurtbot.core.discovery import FEATURES_PACKAGE

GENERAL = "General"

# Any: commands belong to different cogs and take different options.
type AnyCommand = app_commands.Command[Any, ..., Any] | app_commands.Group


class Help(commands.Cog):
    @app_commands.command(description="List everything GurtBot can do")
    async def help(self, interaction: discord.Interaction[GurtBot]) -> None:
        embed = build_help(interaction.client, interaction.permissions)
        await interaction.response.send_message(embed=embed, ephemeral=True)


def build_help(bot: GurtBot, permissions: discord.Permissions) -> discord.Embed:
    """List the commands that someone with these permissions can use, grouped by feature."""
    features: dict[str, list[str]] = {}
    restricted: dict[str, list[str]] = {}
    for command in bot.tree.get_commands():
        required = command.default_permissions
        is_restricted = required is not None
        if is_restricted and not (permissions.administrator or required.is_subset(permissions)):
            continue
        sections = restricted if is_restricted else features
        sections.setdefault(_feature_title(command), []).extend(_describe(bot, command))

    general = [lines[0] for lines in features.values() if len(lines) == 1]
    embed = discord.Embed(
        description="Select a command to start using it.", color=discord.Color.blurple()
    )
    embed.set_author(
        name="GurtBot commands", icon_url=bot.user.display_avatar.url if bot.user else None
    )
    embed.set_footer(text="<required>  [optional]")
    if general:
        embed.add_field(name=GENERAL, value="\n".join(general), inline=False)
    for title, lines in features.items():
        if len(lines) > 1:
            embed.add_field(name=title, value="\n".join(lines), inline=False)
    for title, lines in restricted.items():
        embed.add_field(name=f"{title} (admins)", value="\n".join(lines), inline=False)
    return embed


def _feature_title(command: AnyCommand | app_commands.ContextMenu) -> str:
    feature = (command.module or "").removeprefix(f"{FEATURES_PACKAGE}.").split(".")[0]
    return feature.replace("_", " ").capitalize()


def _describe(bot: GurtBot, command: AnyCommand | app_commands.ContextMenu) -> Iterator[str]:
    if isinstance(command, app_commands.ContextMenu):
        target = "message" if command.type is discord.AppCommandType.message else "person"
        yield _entry(f"**{command.name}**", f"Right-click or hold a {target}, then choose Apps")
        return
    leaves = command.walk_commands() if isinstance(command, app_commands.Group) else [command]
    for leaf in leaves:
        if isinstance(leaf, app_commands.Command):
            usage = [_mention(bot, command.name, leaf.qualified_name)]
            usage += [
                f"`<{option.display_name}>`" if option.required else f"`[{option.display_name}]`"
                for option in leaf.parameters
            ]
            yield _entry(" ".join(usage), leaf.description)


def _entry(usage: str, description: str) -> str:
    return f"{usage}\n-# {description}"


def _mention(bot: GurtBot, root_name: str, full_name: str) -> str:
    """Return a clickable command, or plain text if Discord hasn't told us its ID."""
    command_id = bot.command_ids.get(root_name)
    return f"</{full_name}:{command_id}>" if command_id else f"`/{full_name}`"
