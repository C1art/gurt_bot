import logging
import re
from collections.abc import Awaitable, Callable
from typing import Self

import discord
from discord import app_commands
from discord.ext import commands

from gurtbot.core.bot import GurtBot
from gurtbot.core.errors import handle_interaction_error
from gurtbot.core.views import DeleteView, Page, TemporaryView, show_pages
from gurtbot.features.tallies.service import (
    MAX_NAME_LENGTH,
    Bumped,
    NeedsConfirmation,
    TallyDetails,
    TallyService,
)

logger = logging.getLogger(__name__)

NOTE_TIMEOUT = 60
MAX_SUGGESTIONS = 25
MAX_SUGGESTION_LENGTH = 100

TallyName = app_commands.Range[str, 1, MAX_NAME_LENGTH]
Count = app_commands.Range[int, 0, 1_000_000]
CooldownMinutes = app_commands.Range[int, 0, 24 * 60]

# Edits the public message that shows a tally.
type EditPost = Callable[..., Awaitable[object]]


async def suggest_tallies(
    interaction: discord.Interaction[GurtBot], text: str
) -> list[app_commands.Choice[str]]:
    tallies = await _get_service(interaction.client).suggest(
        _server_id(interaction), text, MAX_SUGGESTIONS
    )
    return [
        app_commands.Choice(
            name=f"#{tally.number} {tally.name} ({tally.count})"[:MAX_SUGGESTION_LENGTH],
            value=str(tally.number),
        )
        for tally in tallies
    ]


class Tallies(commands.GroupCog, name="tally", description="Count how often things happen"):
    def __init__(self, bot: GurtBot, service: TallyService) -> None:
        self._bot = bot
        self.service = service

    async def cog_load(self) -> None:
        # Makes the buttons on messages from before a restart work.
        self._bot.add_dynamic_items(BumpButton)

    async def cog_unload(self) -> None:
        self._bot.remove_dynamic_items(BumpButton)

    @app_commands.command(description="Start counting something")
    @app_commands.describe(name="What to count", start="The count so far, if it isn't 0")
    async def create(
        self, interaction: discord.Interaction[GurtBot], name: TallyName, start: Count = 0
    ) -> None:
        details = await self.service.create(
            server_id=_server_id(interaction),
            creator_id=interaction.user.id,
            name=name,
            start=start,
            unlimited=interaction.permissions.administrator,
        )
        await _post(interaction, details)

    @app_commands.command(description="Add one to a tally")
    @app_commands.describe(tally="Its name or number")
    @app_commands.autocomplete(tally=suggest_tallies)
    async def bump(self, interaction: discord.Interaction[GurtBot], tally: str) -> None:
        server_id = _server_id(interaction)
        number = await self.service.resolve(server_id, tally)
        result = await self.service.bump(
            server_id=server_id,
            number=number,
            person_id=interaction.user.id,
            unlimited=interaction.permissions.administrator,
        )
        if isinstance(result, NeedsConfirmation):
            view = ConfirmBumpView(interaction, self.service, number, edit_post=None)
            await interaction.response.send_message(_ask(result), view=view, ephemeral=True)
            return
        await _post(interaction, result.details)
        await _offer_undo(interaction, self.service, result, interaction.edit_original_response)

    @app_commands.command(description="Show a tally with a button to add to it")
    @app_commands.describe(tally="Its name or number")
    @app_commands.autocomplete(tally=suggest_tallies)
    async def show(self, interaction: discord.Interaction[GurtBot], tally: str) -> None:
        server_id = _server_id(interaction)
        number = await self.service.resolve(server_id, tally)
        await _post(interaction, await self.service.get(server_id, number))

    @app_commands.command(name="list", description="Browse or search all tallies, highest first")
    @app_commands.describe(search="Only tallies containing this text")
    async def list_tallies(
        self,
        interaction: discord.Interaction[GurtBot],
        search: app_commands.Range[str, 1, MAX_NAME_LENGTH] | None = None,
    ) -> None:
        server_id = _server_id(interaction)

        async def load(number: int) -> Page:
            page = await self.service.get_page(server_id, number, search)
            lines = [
                f"**#{tally.number}** {discord.utils.escape_markdown(tally.name)}: "
                f"**{tally.count}**"
                for tally in page.tallies
            ]
            embed = discord.Embed(
                title=f"{'Matching tallies' if search else 'Tallies'} ({page.total})",
                description="\n".join(lines),
                color=discord.Color.blurple(),
            )
            embed.set_footer(text=f"Page {page.number} of {page.count}")
            return Page(embed, page.number, page.count)

        await show_pages(interaction, load)


@app_commands.default_permissions(administrator=True)
class TallyAdmin(commands.GroupCog, name="tally-admin", description="Manage this server's tallies"):
    def __init__(self, service: TallyService) -> None:
        self._service = service

    # The default permissions only hide the commands, and servers can override them.
    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        if not interaction.permissions.administrator:
            raise app_commands.MissingPermissions(["administrator"])
        return True

    @app_commands.command(description="Rename a tally")
    @app_commands.describe(tally="Its name or number", name="The new name")
    @app_commands.autocomplete(tally=suggest_tallies)
    async def rename(
        self, interaction: discord.Interaction[GurtBot], tally: str, name: TallyName
    ) -> None:
        server_id = _server_id(interaction)
        number = await self._service.resolve(server_id, tally)
        details = await self._service.rename(server_id, number, name)
        await interaction.response.send_message(
            "Tally renamed.", embed=tally_embed(details), ephemeral=True
        )

    @app_commands.command(name="set", description="Correct a tally's count")
    @app_commands.describe(tally="Its name or number", count="The right count")
    @app_commands.autocomplete(tally=suggest_tallies)
    async def set_count(
        self, interaction: discord.Interaction[GurtBot], tally: str, count: Count
    ) -> None:
        server_id = _server_id(interaction)
        number = await self._service.resolve(server_id, tally)
        details = await self._service.set_count(server_id, number, count)
        await interaction.response.send_message(
            "Count corrected.", embed=tally_embed(details), ephemeral=True
        )

    @app_commands.command(description="Permanently delete a tally")
    @app_commands.describe(tally="Its name or number")
    @app_commands.autocomplete(tally=suggest_tallies)
    async def delete(self, interaction: discord.Interaction[GurtBot], tally: str) -> None:
        server_id = _server_id(interaction)
        number = await self._service.resolve(server_id, tally)
        details = await self._service.get(server_id, number)
        await interaction.response.send_message(
            "Permanently delete this tally?",
            embed=tally_embed(details),
            view=DeleteView(
                interaction, f"Tally #{number}", lambda: self._service.delete(server_id, number)
            ),
            ephemeral=True,
        )

    @app_commands.command(
        description="Show or change how soon someone can add to the same tally again"
    )
    @app_commands.describe(minutes="Minutes to wait; 0 means no cooldown")
    async def cooldown(
        self,
        interaction: discord.Interaction[GurtBot],
        minutes: CooldownMinutes | None = None,
    ) -> None:
        server_id = _server_id(interaction)
        prefix = ""
        if minutes is None:
            minutes = await self._service.get_cooldown_minutes(server_id)
        else:
            await self._service.set_cooldown_minutes(server_id, minutes)
            prefix = "Cooldown changed. "
        await interaction.response.send_message(
            prefix + _describe_cooldown(minutes), ephemeral=True
        )


class BumpButton(
    discord.ui.DynamicItem[discord.ui.Button[discord.ui.View]],
    template=r"tally:bump:(?P<number>\d+)",
):
    """The +1 button. It keeps working after a restart, because its ID names the tally."""

    def __init__(self, number: int) -> None:
        super().__init__(
            discord.ui.Button(
                label="+1", style=discord.ButtonStyle.success, custom_id=f"tally:bump:{number}"
            )
        )
        self._number = number

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction[discord.Client],
        item: discord.ui.Item[discord.ui.View],
        match: re.Match[str],
        /,
    ) -> Self:
        return cls(int(match["number"]))

    async def callback(self, interaction: discord.Interaction[discord.Client]) -> None:
        try:
            await self._bump(interaction)
        except Exception as error:
            # discord.py doesn't pass errors from these buttons to any handler.
            await handle_interaction_error(interaction, error)

    async def _bump(self, interaction: discord.Interaction[discord.Client]) -> None:
        service = _get_service(interaction.client)
        await interaction.response.defer()
        result = await service.bump(
            server_id=_server_id(interaction),
            number=self._number,
            person_id=interaction.user.id,
            unlimited=interaction.permissions.administrator,
        )
        edit_post = interaction.edit_original_response
        if isinstance(result, NeedsConfirmation):
            view = ConfirmBumpView(interaction, service, self._number, edit_post=edit_post)
            view.note = await interaction.followup.send(
                _ask(result), view=view, ephemeral=True, wait=True
            )
            return
        await _refresh(edit_post, result.details)
        await _offer_undo(interaction, service, result, edit_post)


class NoteView(TemporaryView):
    """Buttons on a private note about a tally."""

    # Set if the note is a follow-up rather than the original reply.
    note: discord.WebhookMessage | None = None

    async def remove_buttons(self) -> None:
        if self.note:
            await self.note.edit(view=None)
        else:
            await super().remove_buttons()


class ConfirmBumpView(NoteView):
    def __init__(
        self,
        interaction: discord.Interaction[discord.Client],
        service: TallyService,
        number: int,
        edit_post: EditPost | None,
    ) -> None:
        """Without edit_post, there's no public message yet and confirming sends one."""
        super().__init__(interaction, timeout=NOTE_TIMEOUT)
        self._service = service
        self._number = number
        self._edit_post = edit_post

    @discord.ui.button(label="Count another")
    async def confirm(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        result = await self._service.bump(
            server_id=_server_id(interaction),
            number=self._number,
            person_id=interaction.user.id,
            unlimited=interaction.permissions.administrator,
            confirmed=True,
        )
        if isinstance(result, NeedsConfirmation):
            raise RuntimeError("A confirmed bump asked for confirmation")
        self.stop()
        await interaction.response.defer()

        edit_post = self._edit_post
        if edit_post:
            await _refresh(edit_post, result.details)
        else:
            post = await interaction.followup.send(
                embed=tally_embed(result.details), view=_tally_view(self._number), wait=True
            )
            edit_post = post.edit
        undo = UndoBumpView(interaction, self._service, result, edit_post)
        await interaction.edit_original_response(content="Added one.", view=undo)


class UndoBumpView(NoteView):
    def __init__(
        self,
        interaction: discord.Interaction[discord.Client],
        service: TallyService,
        bumped: Bumped,
        edit_post: EditPost,
    ) -> None:
        super().__init__(interaction, timeout=NOTE_TIMEOUT)
        self._service = service
        self._bumped = bumped
        self._edit_post = edit_post

    @discord.ui.button(label="Undo")
    async def undo(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        number = self._bumped.details.tally.number
        details = await self._service.undo(_server_id(interaction), number, self._bumped.bump_id)
        self.stop()
        await interaction.response.edit_message(content="Undone.", view=None)
        await _refresh(self._edit_post, details)


async def _post(interaction: discord.Interaction[GurtBot], details: TallyDetails) -> None:
    await interaction.response.send_message(
        embed=tally_embed(details), view=_tally_view(details.tally.number)
    )


async def _refresh(edit_post: EditPost, details: TallyDetails) -> None:
    try:
        await edit_post(embed=tally_embed(details))
    except discord.NotFound:
        logger.info("The message showing tally %d was deleted", details.tally.number)


async def _offer_undo(
    interaction: discord.Interaction[GurtBot] | discord.Interaction[discord.Client],
    service: TallyService,
    bumped: Bumped,
    edit_post: EditPost,
) -> None:
    view = UndoBumpView(interaction, service, bumped, edit_post)
    view.note = await interaction.followup.send("Added one.", view=view, ephemeral=True, wait=True)


def _tally_view(number: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(BumpButton(number))
    return view


def tally_embed(details: TallyDetails) -> discord.Embed:
    tally = details.tally
    description = f"**{tally.count} {'time' if tally.count == 1 else 'times'}**"
    if details.last_bump:
        last_time = discord.utils.format_dt(details.last_bump.bumped_at, "R")
        description += f" · last one {last_time}, added by <@{details.last_bump.person_id}>"
    embed = discord.Embed(
        title=discord.utils.escape_markdown(tally.name),
        description=description,
        color=discord.Color.blurple(),
    )
    return embed.set_author(name=f"Tally #{tally.number}")


def _ask(result: NeedsConfirmation) -> str:
    last_time = discord.utils.format_dt(result.last_bump.bumped_at, "R")
    return f"<@{result.last_bump.person_id}> added one {last_time}. Is this another one?"


def _describe_cooldown(minutes: int) -> str:
    if minutes == 0:
        return "People can add to the same tally as often as they like."
    unit = "minute" if minutes == 1 else f"{minutes} minutes"
    return f"Each person can add to the same tally once every {unit}."


def _get_service(bot: discord.Client) -> TallyService:
    cog = bot.get_cog(Tallies.__cog_name__) if isinstance(bot, commands.Bot) else None
    if not isinstance(cog, Tallies):
        raise RuntimeError("The tallies feature isn't loaded")
    return cog.service


def _server_id(interaction: discord.Interaction[discord.Client]) -> int:
    if interaction.guild_id is None:
        raise app_commands.NoPrivateMessage
    return interaction.guild_id
