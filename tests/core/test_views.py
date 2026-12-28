import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from gurtbot.core.errors import UserError
from gurtbot.core.views import DeleteView, Page, PagesView, TemporaryView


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


def make_interaction() -> MagicMock:
    interaction = MagicMock(edit_original_response=AsyncMock())
    interaction.response.defer = AsyncMock()
    return interaction


async def load_one_of_three(number: int) -> Page:
    return Page(discord.Embed(title=f"Page {number}"), number, count=3)


def test_turning_pages_loads_them_and_disables_buttons_at_the_ends() -> None:
    async def turn() -> None:
        view = PagesView(make_interaction(), load_one_of_three)
        await view.open()
        assert (view.previous.disabled, view.next.disabled) == (True, False)

        for button, title, disabled in (
            (view.next, "Page 2", (False, False)),
            (view.next, "Page 3", (False, True)),
            (view.previous, "Page 2", (False, False)),
        ):
            press = make_interaction()
            await button.callback(press)
            assert press.edit_original_response.await_args is not None
            assert press.edit_original_response.await_args.kwargs["embed"].title == title
            assert (view.previous.disabled, view.next.disabled) == disabled
            assert view.last_interaction is press

    asyncio.run(turn())


@pytest.mark.parametrize("count", [1, 2])
def test_pages_are_private_and_only_have_buttons_if_there_are_several(count: int) -> None:
    async def load(number: int) -> Page:
        return Page(discord.Embed(), number, count)

    interaction = make_interaction()

    async def open_pages() -> None:
        await PagesView(interaction, load).open()

    asyncio.run(open_pages())

    interaction.response.defer.assert_awaited_once_with(ephemeral=True)
    view = interaction.edit_original_response.await_args.kwargs["view"]
    assert (view is not None) is (count > 1)


@pytest.mark.parametrize("dismissed", [False, True])
def test_refreshing_shows_the_same_page_and_survives_a_dismissed_message(dismissed: bool) -> None:
    async def refresh() -> MagicMock:
        view = PagesView(make_interaction(), load_one_of_three)
        press = make_interaction()
        await view.turn_to(press, 2)
        if dismissed:
            gone = discord.NotFound(MagicMock(status=404), "Unknown Message")
            press.edit_original_response.side_effect = gone
        await view.refresh()
        return press

    edits = asyncio.run(refresh()).edit_original_response.await_args_list
    assert [edit.kwargs["embed"].title for edit in edits] == ["Page 2", "Page 2"]


@pytest.mark.parametrize(("choice", "deletions"), [("Delete", 1), ("Cancel", 0)])
def test_deleting_needs_confirmation(choice: str, deletions: int) -> None:
    delete = AsyncMock()
    press = make_interaction()

    async def choose() -> None:
        view = DeleteView(MagicMock(), "Quote #4", delete)
        button = view.confirm if choice == "Delete" else view.cancel
        await button.callback(press)
        assert view.is_finished()

    asyncio.run(choose())

    assert delete.await_count == deletions
    outcome = "Quote #4 was deleted." if deletions else "Quote #4 was kept."
    press.edit_original_response.assert_awaited_once_with(content=outcome, embed=None, view=None)
