import logging
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Self

import discord

from gurtbot.core.errors import handle_interaction_error

logger = logging.getLogger(__name__)

PANEL_TIMEOUT = 5 * 60
CONFIRM_TIMEOUT = 60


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


class ConfirmView(TemporaryView):
    """Asks before doing something that can't be taken back."""

    def __init__(
        self,
        interaction: discord.Interaction[Any],
        label: str,
        action: Callable[[], Awaitable[None]],
        *,
        done: str,
        cancelled: str,
    ) -> None:
        super().__init__(interaction, timeout=CONFIRM_TIMEOUT)
        self.confirm.label = label
        self._action = action
        self._done = done
        self._cancelled = cancelled

    @discord.ui.button(style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        # The action can take longer than the 3 seconds Discord allows for a reply.
        await interaction.response.defer()
        await self._action()
        await self._finish(interaction, self._done)

    @discord.ui.button(label="Cancel")
    async def cancel(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await interaction.response.defer()
        await self._finish(interaction, self._cancelled)

    async def _finish(self, interaction: discord.Interaction, outcome: str) -> None:
        self.stop()
        await interaction.edit_original_response(content=outcome, embed=None, view=None)


class DeleteView(ConfirmView):
    def __init__(
        self,
        interaction: discord.Interaction[Any],
        subject: str,
        delete: Callable[[], Awaitable[None]],
    ) -> None:
        super().__init__(
            interaction,
            "Delete",
            delete,
            done=f"{subject} was deleted.",
            cancelled=f"{subject} was kept.",
        )


@dataclass(frozen=True)
class Content:
    """What a panel shows, with the buttons and menus that make sense right now."""

    text: str | None = None
    embed: discord.Embed | None = None
    items: Sequence[discord.ui.Item[Any]] = ()


class Panel(TemporaryView):
    """A private message that shows the current state and has buttons to change it."""

    def __init__(self, interaction: discord.Interaction[Any]) -> None:
        super().__init__(interaction, timeout=PANEL_TIMEOUT)

    async def load(self) -> Content:
        raise NotImplementedError

    async def open(self) -> None:
        """Send the panel as the reply to the command it was made for."""
        await self.last_interaction.response.defer(ephemeral=True)
        await self.show(self.last_interaction)

    async def show(self, interaction: discord.Interaction[Any]) -> None:
        """Update the panel, through an interaction that was deferred."""
        content = await self.load()
        self.clear_items()
        for item in content.items:
            self.add_item(item)
        await interaction.edit_original_response(
            content=content.text, embed=content.embed, view=self if content.items else None
        )
        self.last_interaction = interaction

    async def refresh(self) -> None:
        """Update the panel after another message's button changed what it shows."""
        try:
            await self.show(self.last_interaction)
        except discord.HTTPException as error:
            # Usually the panel was dismissed, and the change itself worked.
            logger.info("Could not refresh a panel: %s", error)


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


class PagesView(Panel):
    """Shows one page at a time, with buttons for the others if there are any."""

    def __init__(self, interaction: discord.Interaction[Any], load_page: LoadPage) -> None:
        super().__init__(interaction)
        self._load_page = load_page
        self.number = 1

    async def load(self) -> Content:
        page = await self._load_page(self.number)
        self.number = page.number
        self.previous.disabled = page.number == 1
        self.next.disabled = page.number == page.count
        return Content(embed=page.embed, items=[self.previous, self.next] if page.count > 1 else [])

    async def turn_to(self, interaction: discord.Interaction[Any], number: int) -> None:
        await interaction.response.defer()
        self.number = number
        await self.show(interaction)

    @discord.ui.button(label="Previous")
    async def previous(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await self.turn_to(interaction, self.number - 1)

    @discord.ui.button(label="Next")
    async def next(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await self.turn_to(interaction, self.number + 1)
