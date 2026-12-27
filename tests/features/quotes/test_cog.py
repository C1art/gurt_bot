import asyncio
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import app_commands

from gurtbot.core.bot import GurtBot
from gurtbot.core.errors import UserError
from gurtbot.features.quotes.cog import PagesView, QuoteAdmin, Quotes, UndoView, preview
from gurtbot.features.quotes.models import Quote
from gurtbot.features.quotes.service import QuotePage, SaveResult


def make_quote(number: int = 42, *, person_id: int = 1) -> Quote:
    now = datetime(2026, 3, 12, tzinfo=UTC)
    return Quote(
        server_id=10,
        number=number,
        text="I have instincts.",
        person_id=person_id,
        saver_id=2,
        said_at=now,
        saved_at=now,
        channel_id=5,
        message_id=77,
    )


def make_member(user_id: int) -> MagicMock:
    member = MagicMock(spec=discord.Member, id=user_id, mention=f"<@{user_id}>")
    member.display_avatar.url = "https://example.com/avatar.png"
    return member


def make_interaction(*members: MagicMock, admin: bool = False) -> MagicMock:
    interaction = MagicMock()
    interaction.user.id = 2
    interaction.permissions = discord.Permissions(administrator=admin)
    interaction.guild.id = 10
    interaction.guild.query_members = AsyncMock(return_value=list(members))
    interaction.response.defer = AsyncMock()
    interaction.response.edit_message = AsyncMock()
    interaction.response.send_message = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    interaction.client.get_user.return_value = None
    return interaction


def make_message(**details: object) -> MagicMock:
    message = MagicMock(content="hi", webhook_id=None, application_id=None)
    message.configure_mock(**details)
    return message


def shown(interaction: MagicMock) -> dict[str, Any]:
    # Any: the reply can contain text, embeds and buttons.
    return interaction.edit_original_response.await_args.kwargs


# Any: Discord's command payloads are nested JSON.
def load_payloads() -> dict[str, Any]:
    async def load() -> dict[str, Any]:
        bot = GurtBot()
        await bot.load_features()
        found = [
            *bot.tree.get_commands(),
            *bot.tree.get_commands(type=discord.AppCommandType.message),
        ]
        return {command.name: command.to_dict(bot.tree) for command in found}

    return asyncio.run(load())


def test_commands_are_registered_for_servers_and_admin_ones_are_hidden() -> None:
    payloads = load_payloads()

    names = {
        name: {o["name"] for o in payloads[name]["options"]} for name in ("quote", "quote-admin")
    }
    assert names["quote"] == {"add", "random", "show", "list", "search", "top"}
    assert names["quote-admin"] == {"limits", "reset-limits", "reset-usage", "delete"}
    for name in ("quote", "quote-admin", "Save quote"):
        assert payloads[name]["contexts"] == [0]
    assert payloads["quote"]["default_member_permissions"] is None
    assert payloads["quote-admin"]["default_member_permissions"] == 8


def test_admin_commands_check_permissions_even_if_a_server_shows_them_to_everyone() -> None:
    cog = QuoteAdmin(MagicMock())

    with pytest.raises(app_commands.MissingPermissions):
        asyncio.run(cog.interaction_check(make_interaction()))
    assert asyncio.run(cog.interaction_check(make_interaction(admin=True)))


@pytest.mark.parametrize("admin", [True, False])
def test_only_admins_save_without_limits(admin: bool) -> None:
    service = MagicMock(save=AsyncMock(return_value=SaveResult(make_quote(), False)))
    interaction = make_interaction(make_member(1), admin=admin)

    asyncio.run(Quotes(MagicMock(), service).save_message(interaction, make_message()))

    assert service.save.await_args.kwargs["unlimited"] is admin


def test_saved_quote_is_public_and_can_be_undone() -> None:
    service = MagicMock(save=AsyncMock(return_value=SaveResult(make_quote(), False)))
    interaction = make_interaction(make_member(1))

    asyncio.run(Quotes(MagicMock(), service).save_message(interaction, make_message()))

    interaction.response.defer.assert_awaited_once_with(ephemeral=False)
    assert isinstance(shown(interaction)["view"], UndoView)
    embed = shown(interaction)["embed"]
    assert embed.author.name == "Quote #42"
    for expected in ("I have instincts.", "<@1>", "<@2>", "channels/10/5/77"):
        assert expected in embed.description


def test_already_saved_message_is_shown_privately_without_undo() -> None:
    service = MagicMock(save=AsyncMock(return_value=SaveResult(make_quote(), True)))
    interaction = make_interaction(make_member(1))

    asyncio.run(Quotes(MagicMock(), service).save_message(interaction, make_message()))

    interaction.response.defer.assert_awaited_once_with(ephemeral=True)
    assert "view" not in shown(interaction)


def test_bot_command_replies_can_be_quoted_but_webhook_posts_cannot() -> None:
    service = MagicMock(save=AsyncMock(return_value=SaveResult(make_quote(), False)))
    cog = Quotes(MagicMock(), service)

    reply = make_message(webhook_id=9, application_id=9)
    asyncio.run(cog.save_message(make_interaction(make_member(1)), reply))
    service.save.assert_awaited_once()

    for application_id in (None, 9):
        post = make_message(webhook_id=8, application_id=application_id)
        with pytest.raises(UserError, match="webhook"):
            asyncio.run(cog.save_message(make_interaction(), post))
    service.save.assert_awaited_once()


def test_only_the_saver_can_undo() -> None:
    async def press_as(user_id: int) -> MagicMock:
        service = MagicMock(delete=AsyncMock())
        view = UndoView(make_interaction(), service, make_quote())
        interaction = make_interaction()
        interaction.user.id = user_id
        await view.interaction_check(interaction)
        await view.undo.callback(interaction)
        return service

    asyncio.run(press_as(2)).delete.assert_awaited_once_with(10, 42)
    with pytest.raises(UserError, match="saved this quote"):
        asyncio.run(press_as(3))


def test_people_who_left_are_shown_by_username() -> None:
    former = MagicMock(spec=discord.User)
    former.name = "old_friend"
    page = QuotePage([make_quote(2, person_id=3), make_quote(1)], total=2, number=1, count=1)
    service = MagicMock(get_page=AsyncMock(return_value=page))
    interaction = make_interaction(make_member(1))
    interaction.client.fetch_user = AsyncMock(return_value=former)
    cog = Quotes(MagicMock(), service)

    # Any: the decorated command's callback takes the cog as its first argument.
    callback: Any = cog.list_quotes.callback
    asyncio.run(callback(cog, interaction))

    interaction.response.defer.assert_awaited_once_with(ephemeral=True)
    lines = shown(interaction)["embed"].description.splitlines()
    assert lines == [
        "**#2** @old\\_friend: I have instincts.",
        "**#1** <@1>: I have instincts.",
    ]


def test_turning_pages_loads_them_and_disables_buttons_at_the_ends() -> None:
    async def load(number: int) -> QuotePage:
        return QuotePage([make_quote(number)], total=30, number=number, count=3)

    async def turn() -> None:
        first = make_interaction(make_member(1))
        view = PagesView(first, "Quotes", load, await load(1))
        assert (view.previous.disabled, view.next.disabled) == (True, False)

        for button, footer, disabled in (
            (view.next, "Page 2 of 3", (False, False)),
            (view.next, "Page 3 of 3", (False, True)),
            (view.previous, "Page 2 of 3", (False, False)),
        ):
            press = make_interaction(make_member(1))
            await button.callback(press)
            assert shown(press)["embed"].footer.text == footer
            assert (view.previous.disabled, view.next.disabled) == disabled
            assert view.last_interaction is press

    asyncio.run(turn())


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("one\n  two", "one two"),
        ("**loud", r"\*\*loud"),
        ("<a:party_time:123>", r":party\_time:"),
        ("a" * 80, "a" * 80),
        ("a" * 81, "a" * 79 + "…"),
    ],
)
def test_preview_is_one_short_line_without_formatting(text: str, expected: str) -> None:
    assert preview(text) == expected
