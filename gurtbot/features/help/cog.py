from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import batched
from typing import Any, Self

import discord
from discord import app_commands
from discord.ext import commands

from gurtbot.core.bot import GurtBot
from gurtbot.core.discovery import FEATURES_PACKAGE
from gurtbot.core.views import LoadPage, Page, PagesView

GENERAL = "General"
# Few enough to fit on a screen without scrolling.
COMMANDS_PER_PAGE = 8

# Any: commands belong to different cogs and take different options.
type AnyCommand = app_commands.Command[Any, ..., Any] | app_commands.Group


@dataclass(frozen=True)
class Section:
    title: str
    entries: Sequence[str]


class Help(commands.Cog):
    @app_commands.command(description="List everything GurtBot can do")
    async def help(self, interaction: discord.Interaction[GurtBot]) -> None:
        bot = interaction.client
        sections = build_sections(bot, interaction.permissions)

        async def load(number: int) -> Page:
            return build_page(bot, sections, number)

        await interaction.response.defer(ephemeral=True)
        titles = [section.title for section in sections]
        await HelpView(interaction, load, await load(1), titles).display(interaction)


class HelpView(PagesView):
    def __init__(
        self,
        interaction: discord.Interaction[GurtBot],
        load: LoadPage,
        page: Page,
        titles: Sequence[str],
    ) -> None:
        self._titles = titles
        super().__init__(interaction, load, page)

    def _set_page(self, page: Page) -> None:
        super()._set_page(page)
        self.jump.options = [
            discord.SelectOption(label=title, value=str(number), default=number == page.number)
            for number, title in enumerate(self._titles, start=1)
        ]

    @discord.ui.select()
    async def jump(self, interaction: discord.Interaction, select: discord.ui.Select[Self]) -> None:
        await self._turn_to(interaction, int(select.values[0]))


def build_sections(bot: GurtBot, permissions: discord.Permissions) -> list[Section]:
    """Group the commands that someone with these permissions can use, one section per page."""
    features: dict[str, list[str]] = {}
    restricted: dict[str, list[str]] = {}
    for command in bot.tree.get_commands():
        required = command.default_permissions
        is_restricted = required is not None
        if is_restricted and not (permissions.administrator or required.is_subset(permissions)):
            continue
        group = restricted if is_restricted else features
        group.setdefault(_feature_title(command), []).extend(_describe(bot, command))

    # A page for a single command would be a waste, so those share one.
    groups = {GENERAL: [entries[0] for entries in features.values() if len(entries) == 1]}
    for title in dict.fromkeys([*features, *restricted]):
        entries = features.get(title, [])
        if len(entries) > 1:
            groups[title] = entries
        if title in restricted:
            groups[f"{title} (admins)"] = restricted[title]
    return [section for title, entries in groups.items() for section in _split(title, entries)]


def _split(title: str, entries: Sequence[str]) -> Iterator[Section]:
    for part, page_entries in enumerate(batched(entries, COMMANDS_PER_PAGE, strict=False), start=1):
        yield Section(title if part == 1 else f"{title}, part {part}", page_entries)


def build_page(bot: GurtBot, sections: Sequence[Section], number: int) -> Page:
    section = sections[number - 1]
    embed = discord.Embed(
        title=section.title,
        description="\n".join(section.entries),
        color=discord.Color.blurple(),
    )
    embed.set_author(
        name="GurtBot commands", icon_url=bot.user.display_avatar.url if bot.user else None
    )
    embed.set_footer(text=f"Page {number} of {len(sections)}  ·  <required>  [optional]")
    return Page(embed, number, len(sections))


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
