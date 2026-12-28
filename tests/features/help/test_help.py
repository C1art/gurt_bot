import asyncio
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import app_commands

from gurtbot.core.bot import GurtBot
from gurtbot.core.views import Page
from gurtbot.features.help.cog import Help, HelpView, build_page, build_sections

EVERYONE = discord.Permissions.none()
ADMIN = discord.Permissions(administrator=True)


@pytest.fixture
def bot(load_bot: Callable[[], GurtBot]) -> GurtBot:
    return load_bot()


def pages(bot: GurtBot, permissions: discord.Permissions) -> dict[str, str]:
    sections = build_sections(bot, permissions)
    embeds = [build_page(bot, sections, number + 1).embed for number in range(len(sections))]
    return {embed.title or "": embed.description or "" for embed in embeds}


def make_interaction(bot: GurtBot) -> MagicMock:
    interaction = MagicMock(client=bot, permissions=ADMIN, edit_original_response=AsyncMock())
    interaction.response.defer = AsyncMock()
    return interaction


def test_each_feature_has_a_page_followed_by_its_admin_page(bot: GurtBot) -> None:
    found = pages(bot, ADMIN)

    titles = list(found)
    assert titles[0] == "General"
    assert {"Gurt", "Gurt (admins)"} <= set(titles)
    assert titles.index("Quotes (admins)") == titles.index("Quotes") + 1
    assert "`/ping`\n-# Check that the bot is responding" in found["General"]
    assert "`/quote top`\n-# Show who gets quoted the most" in found["Quotes"]
    assert "**Save quote**\n-# Right-click or hold a message" in found["Quotes"]


def test_required_and_optional_fields_are_shown(bot: GurtBot) -> None:
    found = pages(bot, ADMIN)

    assert "`/quote add` `<person>` `<text>`\n" in found["Quotes"]
    assert "`/quote random` `[person]`\n" in found["Quotes"]
    assert "`/quote-admin limits` `[daily]` `[monthly]`\n" in found["Quotes (admins)"]


def test_every_command_is_listed_once_for_admins(bot: GurtBot) -> None:
    text = "\n".join(pages(bot, ADMIN).values())

    for command in bot.tree.walk_commands():
        if isinstance(command, app_commands.Command):
            assert text.count(f"`/{command.qualified_name}`") == 1


def test_admin_commands_are_only_listed_for_admins(bot: GurtBot) -> None:
    assert "/quote-admin delete" in pages(bot, ADMIN)["Quotes (admins)"]
    assert "admin" not in str(pages(bot, EVERYONE))


def test_commands_are_clickable_once_their_ids_are_known(bot: GurtBot) -> None:
    bot.command_ids = {"ping": 11, "quote": 22}

    found = pages(bot, EVERYONE)

    assert "</ping:11>\n" in found["General"]
    assert "</quote add:22> `<person>`" in found["Quotes"]


def test_large_features_are_split_over_pages() -> None:
    bot = GurtBot()
    group = app_commands.Group(name="big", description="Many commands")
    group.module = "gurtbot.features.big.cog"

    async def callback(interaction: discord.Interaction) -> None: ...

    for number in range(17):
        group.command(name=f"c{number}", description="Do it")(callback)
    bot.tree.add_command(group)

    found = pages(bot, EVERYONE)

    assert list(found) == ["Big", "Big, part 2", "Big, part 3"]
    assert [text.count("/big") for text in found.values()] == [8, 8, 1]


def test_help_stays_within_discords_limits_and_describes_every_command(bot: GurtBot) -> None:
    # As long as real IDs, because they count towards the limits.
    bot.command_ids = {command.name: 10**18 for command in bot.tree.get_commands()}

    found = pages(bot, ADMIN)

    # The menu that jumps to a page can't have more options.
    assert len(found) <= 25
    assert all(len(text) <= 4096 for text in found.values())
    # discord.py's placeholder for a missing description.
    assert "-# …" not in str(found)


def test_help_is_private_and_opens_on_the_first_page(bot: GurtBot) -> None:
    interaction = make_interaction(bot)
    cog = Help()
    # Any: the decorated command's callback takes the cog as its first argument.
    callback: Any = cog.help.callback

    asyncio.run(callback(cog, interaction))

    interaction.response.defer.assert_awaited_once_with(ephemeral=True)
    shown = interaction.edit_original_response.await_args.kwargs
    assert shown["embed"].title == "General"
    assert isinstance(shown["view"], HelpView)


def test_menu_jumps_to_a_page_and_follows_the_buttons(bot: GurtBot) -> None:
    async def load(number: int) -> Page:
        return Page(discord.Embed(title=f"Page {number}"), number, count=3)

    def selected(view: HelpView) -> list[str]:
        return [option.label for option in view.jump.options if option.default]

    async def navigate() -> None:
        view = HelpView(make_interaction(bot), load, ["One", "Two", "Three"])
        await view.open()
        assert selected(view) == ["One"]

        press = make_interaction(bot)
        # Private, but it's how discord.py records what someone picked.
        view.jump._values = ["3"]  # pyright: ignore[reportPrivateUsage]
        await view.jump.callback(press)
        assert press.edit_original_response.await_args.kwargs["embed"].title == "Page 3"
        assert selected(view) == ["Three"]
        assert view.next.disabled

        await view.previous.callback(make_interaction(bot))
        assert selected(view) == ["Two"]

    asyncio.run(navigate())
