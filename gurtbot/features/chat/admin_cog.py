from typing import Self

import discord
from discord import app_commands
from discord.ext import commands

from gurtbot.core.bot import GurtBot
from gurtbot.core.errors import handle_interaction_error
from gurtbot.core.views import DeleteView, TemporaryView
from gurtbot.features.chat.cog import MemoryNumber, TalkChannel, get_server, show_memories
from gurtbot.features.chat.joining import JoinService
from gurtbot.features.chat.memory import MemoryService
from gurtbot.features.chat.pacing import SERVER_PACE
from gurtbot.features.chat.service import ChatService

RESET_TIMEOUT = 60
# The most Discord allows in a text box.
MAX_PERSONALITY_LENGTH = 4000


@app_commands.default_permissions(administrator=True)
class GurtAdmin(commands.GroupCog, name="gurt-admin", description="Manage how Gurt talks"):
    def __init__(self, service: ChatService, joining: JoinService, memory: MemoryService) -> None:
        self._service = service
        self._joining = joining
        self._memory = memory

    # The default permissions only hide the commands, and servers can override them.
    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        if not interaction.permissions.administrator:
            raise app_commands.MissingPermissions(["administrator"])
        return True

    @app_commands.command(description="Turn Gurt's chatting off on this server; settings are kept")
    async def off(self, interaction: discord.Interaction[GurtBot]) -> None:
        await self._service.turn(get_server(interaction).id, on=False)
        await interaction.response.send_message(
            "Chatting is off on this server, and nothing is sent to the AI. Everything else still "
            "works, and `/gurt-admin on` brings it back with the same settings.",
            ephemeral=True,
        )

    @app_commands.command(description="Turn Gurt's chatting back on for this server")
    async def on(self, interaction: discord.Interaction[GurtBot]) -> None:
        await self._service.turn(get_server(interaction).id, on=True)
        await interaction.response.send_message("Chatting is on.", ephemeral=True)

    @app_commands.command(description="Show whether chatting is on and how much it's used")
    async def status(self, interaction: discord.Interaction[GurtBot]) -> None:
        server_id = get_server(interaction).id
        status = await self._service.get_status(server_id)
        channel_id = interaction.channel_id or 0
        online = (
            "online right now"
            if await self._joining.is_online(server_id, channel_id)
            else "offline right now"
        )
        if leaves_at := await self._joining.get_leave_time(server_id, channel_id):
            online = (
                "still online because of a chat, until "
                f"{discord.utils.format_dt(leaves_at, 't')} if it says nothing more"
            )
        windows = " · ".join(
            f"{discord.utils.format_dt(window.starts_at, 't')}–"
            f"{discord.utils.format_dt(window.ends_at, 't')}"
            for window in await self._joining.get_windows(server_id)
        )
        await interaction.response.send_message(
            f"Chatting is {'on' if status.is_on else 'off'}. "
            f"Replies today: {status.replies_today} of {SERVER_PACE.daily}. "
            f"Cost in the last 30 days: about ${status.cost:.3f}.\n"
            f"In this channel, Gurt is {online}.\n"
            f"Joins in without a ping today: {windows}\n"
            "-# When one of these times ends, Gurt stays in its chats until 10 minutes after its "
            "last message there. The bot shows as online while Gurt is online in any channel or "
            "server.",
            ephemeral=True,
        )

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
        name="force-online", description="Let Gurt join in without a ping for 5 minutes, to test it"
    )
    async def force_online(self, interaction: discord.Interaction[GurtBot]) -> None:
        until = self._joining.force_online(get_server(interaction).id)
        await interaction.response.send_message(
            f"Gurt is online until {discord.utils.format_dt(until, 'T')}, without the usual "
            "10-minute wait between joining in. The dice and the reply limits still apply.",
            ephemeral=True,
        )

    @app_commands.command(description="Choose whether Gurt talks in a channel and its threads")
    @app_commands.describe(channel="The channel to change", on="Whether Gurt talks there")
    async def channel(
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

    @app_commands.command(description="Read or change the text that describes Gurt's personality")
    async def personality(self, interaction: discord.Interaction[GurtBot]) -> None:
        text = await self._service.get_personality(get_server(interaction).id)
        await interaction.response.send_modal(PersonalityForm(self._service, text))

    @app_commands.command(name="personality-undo", description="Take back the last change")
    async def personality_undo(self, interaction: discord.Interaction[GurtBot]) -> None:
        await self._service.undo_personality(get_server(interaction).id)
        await interaction.response.send_message(
            "The last personality change was undone.", ephemeral=True
        )

    @app_commands.command(
        name="personality-reset", description="Go back to Gurt's default personality"
    )
    async def personality_reset(self, interaction: discord.Interaction[GurtBot]) -> None:
        await interaction.response.send_message(
            "Go back to the default personality?",
            view=ResetView(interaction, self._service, self._memory, get_server(interaction).id),
            ephemeral=True,
        )

    @app_commands.command(description="Show everything Gurt remembers on this server")
    async def memories(self, interaction: discord.Interaction[GurtBot]) -> None:
        await show_memories(interaction, self._memory)

    @app_commands.command(description="Delete one memory, or all of them")
    @app_commands.describe(number="Its number in /gurt-admin memories; leave empty for all")
    async def forget(
        self, interaction: discord.Interaction[GurtBot], number: MemoryNumber | None = None
    ) -> None:
        server_id = get_server(interaction).id
        if number is not None:
            await self._memory.forget(server_id, number)
            await interaction.response.send_message(f"I forgot #{number}.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Permanently delete everything I remember on this server?",
            view=DeleteView(
                interaction,
                "Everything I remembered",
                lambda: self._memory.forget_all(server_id),
            ),
            ephemeral=True,
        )


class PersonalityForm(discord.ui.Modal):
    def __init__(self, service: ChatService, text: str) -> None:
        super().__init__(title="Gurt's personality")
        self._service = service
        self.text = discord.ui.TextInput[Self](
            style=discord.TextStyle.long, default=text, max_length=MAX_PERSONALITY_LENGTH
        )
        self.add_item(
            discord.ui.Label(
                text="How Gurt talks",
                description="The rules about serious topics always apply and aren't shown here.",
                component=self.text,
            )
        )

    async def on_submit(self, interaction: discord.Interaction, /) -> None:
        await self._service.set_personality(
            get_server(interaction).id, interaction.user.id, self.text.value
        )
        await interaction.response.send_message(
            "Personality saved. `/gurt-admin personality-undo` takes it back.", ephemeral=True
        )

    async def on_error(self, interaction: discord.Interaction, error: Exception, /) -> None:
        await handle_interaction_error(interaction, error)


class ResetView(TemporaryView):
    def __init__(
        self,
        interaction: discord.Interaction[GurtBot],
        service: ChatService,
        memory: MemoryService,
        server_id: int,
    ) -> None:
        super().__init__(interaction, timeout=RESET_TIMEOUT)
        self._service = service
        self._memory = memory
        self._server_id = server_id

    @discord.ui.button(label="Reset", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await self._service.reset_personality(self._server_id, interaction.user.id)
        self.stop()
        await interaction.response.edit_message(
            content="Back to the default. `/gurt-admin personality-undo` takes it back.", view=None
        )

    @discord.ui.button(label="Reset and forget everything", style=discord.ButtonStyle.danger)
    async def confirm_and_forget(
        self, interaction: discord.Interaction, _: discord.ui.Button[Self]
    ) -> None:
        await self._service.reset_personality(self._server_id, interaction.user.id)
        await self._memory.forget_all(self._server_id)
        self.stop()
        await interaction.response.edit_message(
            content="Back to the default, and I forgot everything. "
            "`/gurt-admin personality-undo` only brings back the personality.",
            view=None,
        )

    @discord.ui.button(label="Cancel")
    async def cancel(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        self.stop()
        await interaction.response.edit_message(content="Nothing was changed.", view=None)


def _describe_channel(channel: TalkChannel, on: bool) -> str:
    if on:
        return f"I can talk in {channel.mention} again."
    return f"I won't talk in {channel.mention}, and nothing from it is sent to the AI."
