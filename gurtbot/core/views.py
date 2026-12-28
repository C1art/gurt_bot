import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any, Self

import discord

from gurtbot.core.errors import handle_interaction_error

logger = logging.getLogger(__name__)

PAGES_TIMEOUT = 5 * 60
DELETE_TIMEOUT = 60


class TemporaryView(discord.ui.View):
    """Buttons that are removed when they expire and report errors like commands do."""

    # Any: works for interactions from every client type.
    def __init__(self, interaction: discord.Interaction[Any], *, timeout: float) -> None:
        super().__init__(timeout=timeout)
        # Discord only allows edits for 15 minutes after an interaction, so views that
        # stay in use must replace this with the latest one.
        self.last_interaction = interaction

    async def on_error(
        self,
        interaction: discord.Interaction[Any],
        error: Exception,
        item: discord.ui.Item[Any],
        /,
    ) -> None:
        await handle_interaction_error(interaction, error)

    async def on_timeout(self) -> None:
        try:
            await self.remove_buttons()
        except discord.HTTPException as error:
            # Usually the message was deleted or dismissed.
            logger.info("Could not remove expired buttons: %s", error)

    async def remove_buttons(self) -> None:
        await self.last_interaction.edit_original_response(view=None)


class DeleteView(TemporaryView):
    """Asks for confirmation before deleting something."""

    def __init__(
        self,
        interaction: discord.Interaction[Any],
        subject: str,
        delete: Callable[[], Awaitable[None]],
    ) -> None:
        super().__init__(interaction, timeout=DELETE_TIMEOUT)
        self._subject = subject
        self._delete = delete

    @discord.ui.button(label="Delete", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        # Deleting can take longer than the 3 seconds Discord allows for a reply.
        await interaction.response.defer()
        await self._delete()
        await self._finish(interaction, "was deleted")

    @discord.ui.button(label="Cancel")
    async def cancel(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await interaction.response.defer()
        await self._finish(interaction, "was kept")

    async def _finish(self, interaction: discord.Interaction, outcome: str) -> None:
        self.stop()
        await interaction.edit_original_response(
            content=f"{self._subject} {outcome}.", embed=None, view=None
        )


@dataclass(frozen=True)
class Page:
    embed: discord.Embed
    number: int
    count: int


def make_list_page(title: str, lines: Iterable[str], number: int, count: int) -> Page:
    embed = discord.Embed(title=title, description="\n".join(lines), color=discord.Color.blurple())
    embed.set_footer(text=f"Page {number} of {count}")
    return Page(embed, number, count)


type LoadPage = Callable[[int], Awaitable[Page]]


async def show_pages(interaction: discord.Interaction[Any], load: LoadPage) -> None:
    """Privately show the first page, with buttons for the others."""
    await interaction.response.defer(ephemeral=True)
    page = await load(1)
    if page.count > 1:
        await PagesView(interaction, load, page).display(interaction)
    else:
        await interaction.edit_original_response(embed=page.embed)


class PagesView(TemporaryView):
    def __init__(self, interaction: discord.Interaction[Any], load: LoadPage, page: Page) -> None:
        super().__init__(interaction, timeout=PAGES_TIMEOUT)
        self._load = load
        self._set_page(page)

    def _set_page(self, page: Page) -> None:
        self._page = page
        self.previous.disabled = page.number == 1
        self.next.disabled = page.number == page.count

    async def _turn_to(self, interaction: discord.Interaction[Any], number: int) -> None:
        await interaction.response.defer()
        self._set_page(await self._load(number))
        await self.display(interaction)

    async def display(self, interaction: discord.Interaction[Any]) -> None:
        await interaction.edit_original_response(embed=self._page.embed, view=self)
        self.last_interaction = interaction

    @discord.ui.button(label="Previous")
    async def previous(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await self._turn_to(interaction, self._page.number - 1)

    @discord.ui.button(label="Next")
    async def next(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await self._turn_to(interaction, self._page.number + 1)
