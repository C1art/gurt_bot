import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Self

import discord
from discord import app_commands
from discord.ext import commands

from gurtbot.core.bot import GurtBot
from gurtbot.core.errors import handle_interaction_error
from gurtbot.core.views import DeleteView, Page, TemporaryView, show_pages
from gurtbot.features.tallies.models import TallyPost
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


@dataclass(frozen=True)
class Origin:
    """The public message someone is counting on.

    It's edited through their interaction, which works even in channels the bot can't see.
    """

    message_id: int
    edit: Callable[..., Awaitable[object]]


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
        await _post(interaction, self.service, details)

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
            view = ConfirmBumpView(interaction, self.service, number, origin=None)
            await interaction.response.send_message(_ask(result), view=view, ephemeral=True)
            return
        origin = await _post(interaction, self.service, result.details)
        await _offer_undo(interaction, self.service, result, origin)
        await _update_posts(interaction.client, self.service, result.details, origin)

    @app_commands.command(description="Show a tally with a button to add to it")
    @app_commands.describe(tally="Its name or number")
    @app_commands.autocomplete(tally=suggest_tallies)
    async def show(self, interaction: discord.Interaction[GurtBot], tally: str) -> None:
        server_id = _server_id(interaction)
        number = await self.service.resolve(server_id, tally)
        await _post(interaction, self.service, await self.service.get(server_id, number))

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
        await _update_posts(interaction.client, self._service, details)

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
        await _update_posts(interaction.client, self._service, details)

    @app_commands.command(description="Permanently delete a tally")
    @app_commands.describe(tally="Its name or number")
    @app_commands.autocomplete(tally=suggest_tallies)
    async def delete(self, interaction: discord.Interaction[GurtBot], tally: str) -> None:
        server_id = _server_id(interaction)
        number = await self._service.resolve(server_id, tally)
        details = await self._service.get(server_id, number)

        async def delete() -> None:
            posts = await self._service.get_posts(server_id, number)
            await self._service.delete(server_id, number)
            embed = tally_embed(details)
            embed.description = "This tally was deleted."
            await _edit_posts(interaction.client, self._service, posts, embed=embed, view=None)

        await interaction.response.send_message(
            "Permanently delete this tally?",
            embed=tally_embed(details),
            view=DeleteView(interaction, f"Tally #{number}", delete),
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
        if interaction.message is None:
            raise RuntimeError("The +1 button was pressed without a message")
        service = _get_service(interaction.client)
        await interaction.response.defer()
        result = await service.bump(
            server_id=_server_id(interaction),
            number=self._number,
            person_id=interaction.user.id,
            unlimited=interaction.permissions.administrator,
        )
        origin = Origin(interaction.message.id, interaction.edit_original_response)
        await _track(interaction, service, self._number, origin)
        if isinstance(result, NeedsConfirmation):
            view = ConfirmBumpView(interaction, service, self._number, origin=origin)
            view.note = await interaction.followup.send(
                _ask(result), view=view, ephemeral=True, wait=True
            )
            return
        await _edit_origin(origin, result.details)
        await _offer_undo(interaction, service, result, origin)
        await _update_posts(interaction.client, service, result.details, origin)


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
        origin: Origin | None,
    ) -> None:
        """Without an origin, there's no public message yet and confirming sends one."""
        super().__init__(interaction, timeout=NOTE_TIMEOUT)
        self._service = service
        self._number = number
        self._origin = origin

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

        origin = self._origin
        if origin:
            await _edit_origin(origin, result.details)
        else:
            post = await interaction.followup.send(
                embed=tally_embed(result.details), view=_tally_view(self._number), wait=True
            )
            origin = Origin(post.id, post.edit)
            await _track(interaction, self._service, self._number, origin)
        undo = UndoBumpView(interaction, self._service, result, origin)
        await interaction.edit_original_response(content="Added one.", view=undo)
        await _update_posts(interaction.client, self._service, result.details, origin)


class UndoBumpView(NoteView):
    def __init__(
        self,
        interaction: discord.Interaction[discord.Client],
        service: TallyService,
        bumped: Bumped,
        origin: Origin,
    ) -> None:
        super().__init__(interaction, timeout=NOTE_TIMEOUT)
        self._service = service
        self._bumped = bumped
        self._origin = origin

    @discord.ui.button(label="Undo")
    async def undo(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        number = self._bumped.details.tally.number
        details = await self._service.undo(_server_id(interaction), number, self._bumped.bump_id)
        self.stop()
        await interaction.response.edit_message(content="Undone.", view=None)
        await _edit_origin(self._origin, details)
        await _update_posts(interaction.client, self._service, details, self._origin)


async def _post(
    interaction: discord.Interaction[GurtBot], service: TallyService, details: TallyDetails
) -> Origin:
    number = details.tally.number
    response = await interaction.response.send_message(
        embed=tally_embed(details), view=_tally_view(number)
    )
    if response.message_id is None:
        raise RuntimeError("Discord didn't return the ID of the message showing the tally")
    origin = Origin(response.message_id, interaction.edit_original_response)
    await _track(interaction, service, number, origin)
    return origin


async def _track(
    interaction: discord.Interaction[GurtBot] | discord.Interaction[discord.Client],
    service: TallyService,
    number: int,
    origin: Origin,
) -> None:
    if interaction.channel_id is None:
        raise RuntimeError("A tally was shown outside a channel")
    await service.track_post(
        server_id=_server_id(interaction),
        number=number,
        channel_id=interaction.channel_id,
        message_id=origin.message_id,
    )


async def _edit_origin(origin: Origin, details: TallyDetails) -> None:
    try:
        await origin.edit(embed=tally_embed(details))
    except discord.NotFound:
        logger.info("The message showing tally %d was deleted", details.tally.number)


async def _update_posts(
    bot: discord.Client,
    service: TallyService,
    details: TallyDetails,
    origin: Origin | None = None,
) -> None:
    """Show a tally's new state on its messages, except the origin, which is already current."""
    server_id, number = details.tally.server_id, details.tally.number
    posts = await service.get_posts(server_id, number)
    others = [post for post in posts if origin is None or post.message_id != origin.message_id]
    if others:
        # Read again, because someone may have added to it in the meantime.
        latest = await service.get(server_id, number)
        await _edit_posts(bot, service, others, embed=tally_embed(latest))


# Any: passes the new embed and buttons on to discord.py.
async def _edit_posts(
    bot: discord.Client, service: TallyService, posts: Sequence[TallyPost], **changes: Any
) -> None:
    async def edit(post: TallyPost) -> None:
        channel = bot.get_partial_messageable(post.channel_id, guild_id=post.server_id)
        try:
            await channel.get_partial_message(post.message_id).edit(**changes)
        except discord.NotFound:
            await service.forget_post(post.message_id)
        except discord.HTTPException as error:
            # The change itself worked, so this isn't worth an error for the person who made it.
            logger.warning(
                "Could not update a tally's message: server=%s channel=%s: %s",
                post.server_id,
                post.channel_id,
                error,
            )

    await asyncio.gather(*(edit(post) for post in posts))


async def _offer_undo(
    interaction: discord.Interaction[GurtBot] | discord.Interaction[discord.Client],
    service: TallyService,
    bumped: Bumped,
    origin: Origin,
) -> None:
    view = UndoBumpView(interaction, service, bumped, origin)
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
