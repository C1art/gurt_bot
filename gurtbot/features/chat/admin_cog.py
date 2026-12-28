from collections.abc import Awaitable, Callable
from typing import Any, Self

import discord
from discord import app_commands

from gurtbot.core.bot import GurtBot
from gurtbot.core.cogs import HELP_TITLE, AdminCog, get_server
from gurtbot.core.errors import handle_interaction_error
from gurtbot.core.views import CONFIRM_TIMEOUT, Content, Panel, TemporaryView
from gurtbot.features.chat.cog import MemoryPanel, TalkChannel
from gurtbot.features.chat.joining import JoinService
from gurtbot.features.chat.memory import MemoryService
from gurtbot.features.chat.pacing import SERVER_PACE
from gurtbot.features.chat.prompt import DEFAULT_PERSONALITY
from gurtbot.features.chat.service import ChatService

# The most Discord allows in a text box.
MAX_PERSONALITY_LENGTH = 4000


class GurtAdmin(
    AdminCog,
    name="gurt-admin",
    description="Manage how Gurt talks",
    group_extras={HELP_TITLE: "Gurt"},
):
    def __init__(self, service: ChatService, joining: JoinService, memory: MemoryService) -> None:
        self._service = service
        self._joining = joining
        self._memory = memory

    @app_commands.command(description="See how Gurt is doing, turn it off or on, or test it")
    async def status(self, interaction: discord.Interaction[GurtBot]) -> None:
        await StatusPanel(interaction, self._service, self._joining).open()

    @app_commands.command(
        name="reset-usage", description="Give one person, or everyone, all their replies again"
    )
    @app_commands.describe(person="Leave empty to reset everyone")
    async def reset_usage(
        self, interaction: discord.Interaction[GurtBot], person: discord.User | None = None
    ) -> None:
        await self._service.reset_usage(get_server(interaction).id, person.id if person else None)
        await interaction.response.send_message(
            f"{person.mention if person else 'Everyone'} can get replies up to the limits again.",
            ephemeral=True,
        )

    @app_commands.command(
        name="toggle-channel", description="Choose whether Gurt talks in a channel and its threads"
    )
    @app_commands.describe(channel="The channel to change", on="Whether Gurt talks there")
    async def toggle_channel(
        self,
        interaction: discord.Interaction[GurtBot],
        channel: discord.TextChannel
        | discord.VoiceChannel
        | discord.StageChannel
        | discord.ForumChannel,
        on: bool,
    ) -> None:
        await self._service.turn_channel(get_server(interaction).id, channel.id, on=on)
        await interaction.response.send_message(_describe_channel(channel, on), ephemeral=True)

    @app_commands.command(description="Read, change, undo or reset how Gurt talks")
    async def personality(self, interaction: discord.Interaction[GurtBot]) -> None:
        await PersonalityPanel(interaction, self._service, self._memory).open()

    @app_commands.command(description="See and delete what Gurt remembers on this server")
    async def memories(self, interaction: discord.Interaction[GurtBot]) -> None:
        await MemoryPanel(interaction, self._memory).open()


class StatusPanel(Panel):
    def __init__(
        self, interaction: discord.Interaction[GurtBot], service: ChatService, joining: JoinService
    ) -> None:
        super().__init__(interaction)
        self._service = service
        self._joining = joining
        self._server_id = get_server(interaction).id
        self._channel_id = interaction.channel_id or 0

    async def load(self) -> Content:
        status = await self._service.get_status(self._server_id)
        online = (
            "online right now"
            if await self._joining.is_online(self._server_id, self._channel_id)
            else "offline right now"
        )
        if leaves_at := await self._joining.get_leave_time(self._server_id, self._channel_id):
            online = (
                "still online because of a chat, until "
                f"{discord.utils.format_dt(leaves_at, 't')} if it says nothing more"
            )
        windows = " · ".join(
            f"{discord.utils.format_dt(window.starts_at, 't')}–"
            f"{discord.utils.format_dt(window.ends_at, 't')}"
            for window in await self._joining.get_windows(self._server_id)
        )
        chatting = (
            "Chatting is on."
            if status.is_on
            else "Chatting is off on this server, and nothing is sent to the AI. Everything else "
            "still works, and turning it back on keeps all settings."
        )
        text = (
            f"{chatting} "
            f"Replies today: {status.replies_today} of {SERVER_PACE.daily}. "
            f"Cost in the last 30 days: about ${status.cost:.3f}.\n"
            f"In this channel, Gurt is {online}.\n"
            f"Joins in without a ping today: {windows}\n"
            "-# When one of these times ends, Gurt stays in its chats until 10 minutes after its "
            "last message there. The bot shows as online while Gurt is online in any channel or "
            "server."
        )
        switch = self.turn_off if status.is_on else self.turn_on
        return Content(text=text, items=[switch, self.force_online])

    @discord.ui.button(label="Turn chatting off", style=discord.ButtonStyle.danger)
    async def turn_off(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await self._turn(interaction, on=False)

    @discord.ui.button(label="Turn chatting on", style=discord.ButtonStyle.success)
    async def turn_on(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await self._turn(interaction, on=True)

    async def _turn(self, interaction: discord.Interaction, *, on: bool) -> None:
        await interaction.response.defer()
        await self._service.turn(self._server_id, on=on)
        await self.show(interaction)

    @discord.ui.button(label="Force online")
    async def force_online(
        self, interaction: discord.Interaction, _: discord.ui.Button[Self]
    ) -> None:
        await interaction.response.defer()
        until = self._joining.force_online(self._server_id)
        await self.show(interaction)
        await interaction.followup.send(
            f"Gurt is online until {discord.utils.format_dt(until, 'T')}, without the usual "
            "10-minute wait between joining in. The dice and the reply limits still apply.",
            ephemeral=True,
        )


class PersonalityPanel(Panel):
    # Any: works for interactions from every client type.
    def __init__(
        self, interaction: discord.Interaction[Any], service: ChatService, memory: MemoryService
    ) -> None:
        super().__init__(interaction)
        self._service = service
        self._memory = memory
        self._server_id = get_server(interaction).id

    async def load(self) -> Content:
        text = await self._service.get_personality(self._server_id)
        embed = discord.Embed(
            title="Gurt's personality", description=text, color=discord.Color.blurple()
        )
        if text == DEFAULT_PERSONALITY:
            embed.set_footer(text="This is the default.")
        return Content(embed=embed, items=[self.edit, self.undo, self.reset])

    @discord.ui.button(label="Edit", style=discord.ButtonStyle.primary)
    async def edit(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        text = await self._service.get_personality(self._server_id)
        await interaction.response.send_modal(PersonalityForm(self._service, text, self._replace))

    async def _replace(self, interaction: discord.Interaction) -> None:
        # Writing can take longer than this panel's buttons last.
        self.stop()
        await PersonalityPanel(interaction, self._service, self._memory).show(interaction)

    @discord.ui.button(label="Undo last change")
    async def undo(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await interaction.response.defer()
        await self._service.undo_personality(self._server_id)
        await self.show(interaction)

    @discord.ui.button(label="Reset to default", style=discord.ButtonStyle.danger)
    async def reset(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await interaction.response.send_message(
            "Go back to the default personality?",
            view=ResetView(interaction, self._service, self._memory, self.refresh),
            ephemeral=True,
        )


class PersonalityForm(discord.ui.Modal):
    def __init__(
        self,
        service: ChatService,
        text: str,
        on_saved: Callable[[discord.Interaction], Awaitable[None]],
    ) -> None:
        super().__init__(title="Gurt's personality")
        self._service = service
        self._on_saved = on_saved
        self.text = discord.ui.TextInput[Self](
            style=discord.TextStyle.long, default=text, max_length=MAX_PERSONALITY_LENGTH
        )
        self.add_item(
            discord.ui.Label(
                text="How Gurt talks",
                description="Rules about serious topics always apply. Moods come from a line like "
                '"Moods: happy, grumpy".',
                component=self.text,
            )
        )

    async def on_submit(self, interaction: discord.Interaction, /) -> None:
        await interaction.response.defer()
        await self._service.set_personality(
            get_server(interaction).id, interaction.user.id, self.text.value
        )
        await self._on_saved(interaction)

    async def on_error(self, interaction: discord.Interaction, error: Exception, /) -> None:
        await handle_interaction_error(interaction, error)


class ResetView(TemporaryView):
    def __init__(
        self,
        interaction: discord.Interaction,
        service: ChatService,
        memory: MemoryService,
        on_reset: Callable[[], Awaitable[None]],
    ) -> None:
        super().__init__(interaction, timeout=CONFIRM_TIMEOUT)
        self._service = service
        self._memory = memory
        self._on_reset = on_reset
        self._server_id = get_server(interaction).id

    @discord.ui.button(label="Reset", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await self._service.reset_personality(self._server_id, interaction.user.id)
        self.stop()
        await interaction.response.edit_message(
            content="Back to the default. Undoing takes it back.", view=None
        )
        await self._on_reset()

    @discord.ui.button(label="Reset and delete all memories", style=discord.ButtonStyle.danger)
    async def confirm_and_delete(
        self, interaction: discord.Interaction, _: discord.ui.Button[Self]
    ) -> None:
        await self._service.reset_personality(self._server_id, interaction.user.id)
        await self._memory.forget_all(self._server_id)
        self.stop()
        await interaction.response.edit_message(
            content="Back to the default, and all memories were deleted. "
            "Undoing only brings back the personality.",
            view=None,
        )
        await self._on_reset()

    @discord.ui.button(label="Cancel")
    async def cancel(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        self.stop()
        await interaction.response.edit_message(content="Nothing was changed.", view=None)


def _describe_channel(channel: TalkChannel, on: bool) -> str:
    if on:
        return f"I can talk in {channel.mention} again."
    return f"I won't talk in {channel.mention}, and nothing from it is sent to the AI."
