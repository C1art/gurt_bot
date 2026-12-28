import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from gurtbot.core.bot import GurtBot
from gurtbot.features.chat.joining import JoinService
from gurtbot.features.chat.prompt import ChatMessage
from gurtbot.features.chat.scoring import Cue, has_name
from gurtbot.features.chat.service import NOTHING, ChannelState, ChatService, Reply

logger = logging.getLogger(__name__)

# People often split one thought over several messages.
WAIT_SECONDS = 3
HISTORY_LENGTH = 50
TYPING_SECONDS_PER_LETTER = 0.04
MAX_TYPING_SECONDS = 3
MAX_LISTED_CHANNELS = 40
NEEDED_PERMISSIONS = discord.Permissions(
    view_channel=True, send_messages=True, read_message_history=True
)

type TalkChannel = (
    discord.TextChannel | discord.VoiceChannel | discord.StageChannel | discord.ForumChannel
)


class Gurt(commands.GroupCog, name="gurt", description="Control how Gurt talks with you"):
    def __init__(
        self,
        bot: GurtBot,
        service: ChatService,
        joining: JoinService,
        on_unload: Callable[[], Awaitable[None]],
    ) -> None:
        self._bot = bot
        self._service = service
        self._joining = joining
        self._on_unload = on_unload
        # Channels where an answer is being made, and the newest message waiting for one.
        self._busy: set[int] = set()
        self._waiting: dict[int, tuple[discord.Message, Cue]] = {}

    async def cog_load(self) -> None:
        self._bot.reply_checks.append(self.allows_automatic_reply)

    async def cog_unload(self) -> None:
        self._bot.reply_checks.remove(self.allows_automatic_reply)
        await self._on_unload()

    async def allows_automatic_reply(self, message: discord.Message) -> bool:
        if message.guild is None:
            return True
        channel_id = settings_channel_id(message.channel)
        state = await self._service.get_channel_state(message.guild.id, channel_id)
        if not state.allows_uninvited:
            return False
        # A message to Gurt gets an answer already, so it doesn't need a second one.
        return not self._is_for_gurt(message) or not await self._service.can_answer(
            message.guild.id, channel_id, message.author.id
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.webhook_id or message.guild is None:
            return
        channel_id = message.channel.id
        self._joining.hear(channel_id, message.author.id)
        cue = self._get_cue(message)
        if cue is None or not await self._may_answer(message, message.guild.id, cue):
            return

        self._waiting[channel_id] = message, cue
        if channel_id in self._busy:
            return
        self._busy.add(channel_id)
        try:
            while channel_id in self._waiting:
                await asyncio.sleep(WAIT_SECONDS)
                await self._answer(*self._waiting.pop(channel_id), message.guild.id)
        except discord.Forbidden as error:
            logger.warning(
                "Not allowed to chat: server=%s channel=%s (%s)",
                message.guild.id,
                channel_id,
                error.text,
            )
        except discord.HTTPException as error:
            # Usually the message was deleted in the meantime.
            logger.warning("Could not post a chat reply: %s", error)
        finally:
            self._busy.discard(channel_id)
            self._waiting.pop(channel_id, None)

    def _get_cue(self, message: discord.Message) -> Cue | None:
        if self._is_for_gurt(message):
            return Cue.PING
        text = read_text(message)
        if has_name(text):
            return Cue.NAME
        return Cue.FOLLOW_UP if text and self._joining.is_talking(message.channel.id) else None

    async def _may_answer(self, message: discord.Message, server_id: int, cue: Cue) -> bool:
        if not await self._service.can_answer(
            server_id,
            settings_channel_id(message.channel),
            message.author.id,
            is_invited=cue is Cue.PING,
        ):
            return False
        if cue is Cue.PING:
            return True
        joins = await self._joining.should_join(
            server_id=server_id,
            channel_id=message.channel.id,
            person_id=message.author.id,
            text=read_text(message),
            is_to_someone_else=bool(message.mentions) or _get_replied_to(message) is not None,
            cue=cue,
        )
        # Never takes the place of a ping that's already being answered.
        return joins and message.channel.id not in self._busy

    def _is_for_gurt(self, message: discord.Message) -> bool:
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return False
        me = self._bot.user
        replied_to = _get_replied_to(message)
        return me is not None and (
            me in message.mentions or (replied_to is not None and replied_to.author.id == me.id)
        )

    async def _answer(self, message: discord.Message, cue: Cue, server_id: int) -> None:
        history = [found async for found in message.channel.history(limit=HISTORY_LENGTH)]
        replied_to = _get_replied_to(message)
        reply = await self._service.respond(
            server_id=server_id,
            channel_id=settings_channel_id(message.channel),
            person_id=message.author.id,
            messages=self._read(history[::-1]),
            target_id=message.id,
            earlier=self._read([replied_to] if replied_to else []),
            cue=cue,
        )
        await _post(message, reply)
        if reply != NOTHING:
            await self._joining.note_reply(server_id, message.channel.id, message.author.id, cue)

    def _read(self, messages: Sequence[discord.Message]) -> list[ChatMessage]:
        return [
            ChatMessage(
                id=message.id,
                author_id=message.author.id,
                name=self._name(message.author),
                text=text,
                sent_at=message.created_at,
                reply_to=self._name(replied_to.author)
                if (replied_to := _get_replied_to(message))
                else None,
            )
            for message in messages
            if (text := read_text(message))
        ]

    def _name(self, user: discord.User | discord.Member) -> str:
        is_me = self._bot.user is not None and user.id == self._bot.user.id
        return "Gurt" if is_me else user.display_name

    @app_commands.command(description="Make Gurt stay quiet in this channel for a while")
    @app_commands.describe(hours="How long, 3 hours if left empty")
    async def quiet(
        self, interaction: discord.Interaction[GurtBot], hours: app_commands.Range[int, 1, 24] = 3
    ) -> None:
        until = await self._service.quiet(
            get_server(interaction).id, _current_channel_id(interaction), interaction.user.id, hours
        )
        await interaction.response.send_message(
            f"I'll stay quiet in this channel until {discord.utils.format_dt(until, 't')}. "
            "`/gurt wake` ends it early."
        )

    @app_commands.command(description="End the quiet time in this channel")
    async def wake(self, interaction: discord.Interaction[GurtBot]) -> None:
        await self._service.wake(
            get_server(interaction).id,
            _current_channel_id(interaction),
            interaction.user.id,
            is_admin=interaction.permissions.administrator,
        )
        await interaction.response.send_message("I'm back.")

    @app_commands.command(description="Show where Gurt can and can't talk")
    async def channels(self, interaction: discord.Interaction[GurtBot]) -> None:
        server = get_server(interaction)
        states = await self._service.list_channel_states(server.id)
        embed = describe_channels(server, interaction.user, states)
        if not await self._service.is_on(server.id):
            embed.set_footer(text="An admin turned Gurt's chatting off on this whole server.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="opt-out", description="Keep your messages away from Gurt's AI")
    async def opt_out(self, interaction: discord.Interaction[GurtBot]) -> None:
        await self._service.opt_out(get_server(interaction).id, interaction.user.id)
        await interaction.response.send_message(
            "Your messages won't be sent to the AI anymore, and I won't answer you. "
            "Commands still work, and `/gurt opt-in` undoes this.",
            ephemeral=True,
        )

    @app_commands.command(name="opt-in", description="Let Gurt talk with you again")
    async def opt_in(self, interaction: discord.Interaction[GurtBot]) -> None:
        await self._service.opt_in(get_server(interaction).id, interaction.user.id)
        await interaction.response.send_message("I can talk with you again.", ephemeral=True)


async def _post(message: discord.Message, reply: Reply) -> None:
    if reply.emoji:
        try:
            await message.add_reaction(reply.emoji)
        except discord.Forbidden:
            # Reacting has its own permission, so the text may still work.
            logger.warning("Not allowed to add reactions: channel=%s", message.channel.id)
    if not reply.text:
        return
    async with message.channel.typing():
        await asyncio.sleep(min(len(reply.text) * TYPING_SECONDS_PER_LETTER, MAX_TYPING_SECONDS))
    nobody = discord.AllowedMentions.none()
    is_newest = getattr(message.channel, "last_message_id", None) == message.id
    if is_newest:
        await message.channel.send(reply.text, allowed_mentions=nobody)
    else:
        await message.reply(reply.text, allowed_mentions=nobody)


def _get_replied_to(message: discord.Message) -> discord.Message | None:
    # Forwarded messages have a reference too.
    if message.type is not discord.MessageType.reply or message.reference is None:
        return None
    resolved = message.reference.resolved
    return resolved if isinstance(resolved, discord.Message) else None


def read_text(message: discord.Message) -> str:
    """Return what a message says, in the way the AI should see it."""
    if message.type not in (discord.MessageType.default, discord.MessageType.reply):
        return ""
    parts = [re.sub(r"<a?(:\w+:)\d+>", r"\1", message.clean_content)]
    parts += [f"[sticker: {sticker.name}]" for sticker in message.stickers]
    for attachment in message.attachments:
        is_image = (attachment.content_type or "").startswith("image/")
        parts.append("[image]" if is_image else "[file]")
    return " ".join(part for part in parts if part.strip())


def describe_channels(
    server: discord.Guild,
    person: discord.User | discord.Member,
    states: Mapping[int, ChannelState],
) -> discord.Embed:
    groups: dict[str, list[str]] = {
        "Can talk": [],
        "Quiet for now": [],
        "Turned off by an admin": [],
        "Missing Discord permissions": [],
    }
    for channel in server.channels:
        if isinstance(channel, discord.CategoryChannel) or not (
            isinstance(person, discord.Member) and channel.permissions_for(person).view_channel
        ):
            continue
        state = states.get(channel.id, ChannelState())
        if not channel.permissions_for(server.me).is_superset(NEEDED_PERMISSIONS):
            group = "Missing Discord permissions"
        elif not state.is_on:
            group = "Turned off by an admin"
        else:
            group = "Quiet for now" if state.is_quiet else "Can talk"
        groups[group].append(channel.mention)

    embed = discord.Embed(title="Where Gurt talks", color=discord.Color.blurple())
    for name, channels in groups.items():
        if channels:
            shown = " ".join(channels[:MAX_LISTED_CHANNELS])
            hidden = len(channels) - MAX_LISTED_CHANNELS
            embed.add_field(
                name=name, value=f"{shown} and {hidden} more" if hidden > 0 else shown, inline=False
            )
    return embed


def settings_channel_id(channel: discord.abc.Snowflake) -> int:
    """Return the channel whose settings apply: threads follow the channel they're in."""
    return channel.parent_id if isinstance(channel, discord.Thread) else channel.id


def _current_channel_id(interaction: discord.Interaction[GurtBot]) -> int:
    channel = interaction.channel
    if isinstance(channel, discord.Thread):
        return channel.parent_id
    if interaction.channel_id is None:
        raise app_commands.NoPrivateMessage
    return interaction.channel_id


# Any: works for interactions from every client type.
def get_server(interaction: discord.Interaction[Any]) -> discord.Guild:
    if interaction.guild is None:
        raise app_commands.NoPrivateMessage
    return interaction.guild
