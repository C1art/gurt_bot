import asyncio
import logging
import re
import textwrap
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import timedelta
from typing import Any, Self

import discord
from discord import app_commands
from discord.ext import commands

from gurtbot.core.bot import GurtBot
from gurtbot.core.cogs import HELP_TITLE, get_server
from gurtbot.core.errors import UserError, handle_interaction_error
from gurtbot.core.views import ConfirmView, Content, DeleteView, Page, PagesView, make_list_page
from gurtbot.features.chat.joining import JoinService
from gurtbot.features.chat.memory import MemoryService
from gurtbot.features.chat.pacing import PERSON_PACE
from gurtbot.features.chat.prompt import ChatMessage
from gurtbot.features.chat.recall import Memory
from gurtbot.features.chat.scoring import Cue, has_name
from gurtbot.features.chat.service import NOTHING, ChannelState, ChatService, Reply, Usage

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


class Gurt(
    commands.GroupCog,
    name="gurt",
    description="Control how Gurt talks with you",
    group_extras={HELP_TITLE: "Gurt"},
):
    def __init__(
        self,
        bot: GurtBot,
        service: ChatService,
        joining: JoinService,
        memory: MemoryService,
        on_unload: Callable[[], Awaitable[None]],
    ) -> None:
        self._bot = bot
        self._service = service
        self._joining = joining
        self._memory = memory
        self._on_unload = on_unload
        # Channels where an answer is being made, and the newest message waiting for one.
        self._busy: set[int] = set()
        self._waiting: dict[int, tuple[discord.Message, Cue]] = {}

    async def cog_load(self) -> None:
        self._bot.reply_checks.append(self.allows_automatic_reply)
        self._bot.add_view(WakeView(self._service))

    async def cog_unload(self) -> None:
        self._bot.reply_checks.remove(self.allows_automatic_reply)
        await self._on_unload()

    async def allows_automatic_reply(self, message: discord.Message) -> bool:
        if message.guild is None:
            return True
        channel_id = settings_channel_id(message.channel)
        state = await self._service.get_channel_state(message.guild.id, channel_id)
        if not state.can_talk:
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
                await self._try_answer(*self._waiting.pop(channel_id), message.guild.id)
        finally:
            self._busy.discard(channel_id)
            self._waiting.pop(channel_id, None)

    async def _try_answer(self, message: discord.Message, cue: Cue, server_id: int) -> None:
        try:
            await self._answer(message, cue, server_id)
        except discord.Forbidden as error:
            logger.warning(
                "Not allowed to chat: server=%s channel=%s (%s)",
                server_id,
                message.channel.id,
                error.text,
            )
        except discord.HTTPException as error:
            # Usually the message was deleted in the meantime.
            logger.warning("Could not post a chat reply: %s", error)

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
            messages=read_messages(history[::-1], self._bot.user),
            target_id=message.id,
            earlier=read_messages([replied_to] if replied_to else [], self._bot.user),
            cue=cue,
        )
        posted = await _post(message, reply)
        if reply != NOTHING:
            await self._joining.note_reply(server_id, message.channel.id, message.author.id, cue)
        if posted:
            self._memory.watch_reply(
                posted.id,
                server_id=server_id,
                person_id=message.author.id,
                name=message.author.display_name,
                said=read_text(message),
                reply=reply.text,
            )
            await self._memory.note_visit(
                server_id, settings_channel_id(message.channel), message.channel.id
            )

    @app_commands.command(description="Make Gurt stay quiet in this channel, or wake it up")
    @app_commands.describe(hours="How long, 3 hours if left empty")
    async def quiet(
        self,
        interaction: discord.Interaction[GurtBot],
        hours: app_commands.Range[int, 1, 24] | None = None,
    ) -> None:
        until = await self._service.quiet(
            get_server(interaction).id, _current_channel_id(interaction), interaction.user.id, hours
        )
        await interaction.response.send_message(
            f"I'll stay quiet in this channel until {discord.utils.format_dt(until, 't')}.",
            view=WakeView(self._service),
        )

    @app_commands.command(description="Show where Gurt can and can't talk")
    async def channels(self, interaction: discord.Interaction[GurtBot]) -> None:
        server = get_server(interaction)
        states = await self._service.list_channel_states(server.id)
        embed = describe_channels(server, interaction.user, states)
        if not await self._service.is_on(server.id):
            embed.set_footer(text="An admin turned Gurt's chatting off on this whole server.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(
        description="See your replies left and what Gurt remembers about you, or opt out"
    )
    async def me(self, interaction: discord.Interaction[GurtBot]) -> None:
        await MePanel(interaction, self._service, self._memory).open()


class WakeView(discord.ui.View):
    """Ends the quiet time. Its fixed ID makes it work for hours, even after a restart."""

    def __init__(self, service: ChatService) -> None:
        super().__init__(timeout=None)
        self._service = service

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
        item: discord.ui.Item[Self],
        /,
    ) -> None:
        await handle_interaction_error(interaction, error)

    @discord.ui.button(label="Wake up", custom_id="gurt:wake")
    async def wake(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await self._service.wake(
            get_server(interaction).id,
            _current_channel_id(interaction),
            interaction.user.id,
            is_admin=interaction.permissions.administrator,
        )
        await interaction.response.edit_message(view=None)
        await interaction.followup.send(
            f"I'm back. {interaction.user.mention} woke me up.",
            allowed_mentions=discord.AllowedMentions.none(),
        )


class MemoryPanel(PagesView):
    """Lists what Gurt remembers about one person, or about everyone, and can delete it."""

    def __init__(
        self,
        interaction: discord.Interaction[GurtBot],
        memory: MemoryService,
        person_id: int | None = None,
    ) -> None:
        super().__init__(interaction, self._load_memories)
        self._memory = memory
        self._server_id = get_server(interaction).id
        self._person_id = person_id

    async def _load_memories(self, number: int) -> Page:
        page = await self._memory.get_page(self._server_id, number, self._person_id)
        self.delete_one.options = [
            discord.SelectOption(
                # Menus can't show mentions, and Discord allows at most 100 characters.
                label=textwrap.shorten(f"#{found.id} {found.describe({})}", 100, placeholder="…"),
                value=str(found.id),
            )
            for found in page.memories
        ]
        whose = "" if self._person_id is None else " about you"
        lines = [_describe_memory(found) for found in page.memories] or ["Nothing yet."]
        title = f"What Gurt remembers{whose} ({page.total})"
        return make_list_page(title, lines, page.number, page.count)

    async def load(self) -> Content:
        content = await super().load()
        if not self.delete_one.options:
            return content
        return replace(content, items=[self.delete_one, *content.items, self.delete_all])

    @discord.ui.select(placeholder="Delete one of these")
    async def delete_one(
        self, interaction: discord.Interaction, select: discord.ui.Select[Self]
    ) -> None:
        await interaction.response.defer()
        await self._memory.forget(self._server_id, int(select.values[0]), self._person_id)
        await self.show(interaction)

    @discord.ui.button(label="Delete all", style=discord.ButtonStyle.danger)
    async def delete_all(
        self, interaction: discord.Interaction, _: discord.ui.Button[Self]
    ) -> None:
        where = "on this server" if self._person_id is None else "about you"

        async def delete() -> None:
            await self._memory.forget_all(self._server_id, self._person_id)
            await self.refresh()

        await interaction.response.send_message(
            f"Permanently delete everything I remember {where}?",
            view=DeleteView(interaction, f"Everything I remembered {where}", delete),
            ephemeral=True,
        )


class MePanel(MemoryPanel):
    def __init__(
        self, interaction: discord.Interaction[GurtBot], service: ChatService, memory: MemoryService
    ) -> None:
        self._user_id = interaction.user.id
        super().__init__(interaction, memory, self._user_id)
        self._service = service

    async def load(self) -> Content:
        content = await super().load()
        try:
            text = _describe_usage(await self._service.get_usage(self._server_id, self._user_id))
        except UserError as error:
            # Says why this person gets no replies. The rest still works then.
            text = str(error)
        is_out = await self._service.is_opted_out(self._server_id, self._user_id)
        choice = self.opt_in if is_out else self.opt_out
        return replace(content, text=text, items=[*content.items, choice])

    @discord.ui.button(label="Opt out")
    async def opt_out(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        async def opt_out() -> None:
            await self._service.opt_out(self._server_id, self._user_id)
            await self.refresh()

        await interaction.response.send_message(
            "Opt out? Your messages won't be sent to the AI anymore, and I won't answer you. "
            "Everything I remember about you is permanently deleted. Commands still work, and you "
            "can opt in again.",
            view=ConfirmView(
                interaction,
                "Opt out",
                opt_out,
                done="You opted out. `/gurt me` lets you opt in again.",
                cancelled="Nothing was changed.",
            ),
            ephemeral=True,
        )

    @discord.ui.button(label="Opt in", style=discord.ButtonStyle.success)
    async def opt_in(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await interaction.response.defer()
        await self._service.opt_in(self._server_id, self._user_id)
        await self.show(interaction)


def _describe_usage(usage: Usage) -> str:
    lines = [
        f"You've used **{usage.used_today} of {PERSON_PACE.daily}** replies today. "
        f"That starts over at {discord.utils.format_dt(usage.resets_at, 't')}."
    ]
    if usage.is_budget_used_up:
        lines.append("Gurt's monthly budget is used up, so nobody gets replies right now.")
    elif usage.server_next_at:
        next_time = discord.utils.format_dt(usage.server_next_at, "t")
        lines.append(f"This whole server is out of replies until {next_time}.")
    elif usage.ready:
        lines.append(f"You can get **{usage.ready}** right now.")
    else:
        next_time = discord.utils.format_dt(usage.next_at, "t")
        lines.append(f"You're out for now, and your next one is ready at {next_time}.")
    lines.append(
        f"-# You can get up to {PERSON_PACE.burst} in a row, and one comes back every "
        f"{PERSON_PACE.refill // timedelta(minutes=1)} minutes. It's free when Gurt only joins in "
        "because someone said its name."
    )
    return "\n".join(lines)


def _describe_memory(memory: Memory) -> str:
    text = discord.utils.escape_markdown(memory.text)
    if memory.reply is None:
        return f"**#{memory.id}** {text}"
    # A page of long replies wouldn't fit in an embed.
    reply = discord.utils.escape_markdown(textwrap.shorten(memory.reply, 100, placeholder="…"))
    return f"**#{memory.id}** 😂 “{text}” → “{reply}”"


async def _post(message: discord.Message, reply: Reply) -> discord.Message | None:
    """Return the message with the reply's text, if it has any."""
    if reply.emoji:
        try:
            await message.add_reaction(reply.emoji)
        except discord.Forbidden:
            # Reacting has its own permission, so the text may still work.
            logger.warning("Not allowed to add reactions: channel=%s", message.channel.id)
        except discord.HTTPException as error:
            if error.status != 400:
                raise
            # The AI can pick anything, including what isn't an emoji on Discord.
            logger.warning("Discord refused the reaction %r: %s", reply.emoji, error)
    if not reply.text:
        return None
    async with message.channel.typing():
        await asyncio.sleep(min(len(reply.text) * TYPING_SECONDS_PER_LETTER, MAX_TYPING_SECONDS))
    nobody = discord.AllowedMentions.none()
    is_newest = getattr(message.channel, "last_message_id", None) == message.id
    if is_newest:
        return await message.channel.send(reply.text, allowed_mentions=nobody)
    return await message.reply(reply.text, allowed_mentions=nobody)


def _get_replied_to(message: discord.Message) -> discord.Message | None:
    # Forwarded messages have a reference too.
    if message.type is not discord.MessageType.reply or message.reference is None:
        return None
    resolved = message.reference.resolved
    return resolved if isinstance(resolved, discord.Message) else None


def read_messages(
    messages: Sequence[discord.Message], me: discord.ClientUser | None
) -> list[ChatMessage]:
    """Turn messages into what the AI sees, leaving out those that say nothing."""

    def get_name(user: discord.User | discord.Member) -> str:
        return "Gurt" if me is not None and user.id == me.id else user.display_name

    return [
        ChatMessage(
            id=message.id,
            author_id=message.author.id,
            name=get_name(message.author),
            text=text,
            sent_at=message.created_at,
            reply_to=get_name(replied_to.author)
            if (replied_to := _get_replied_to(message))
            else None,
            is_gurt=me is not None and message.author.id == me.id,
        )
        for message in messages
        if (text := read_text(message))
    ]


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


# Any: works for interactions from every client type.
def _current_channel_id(interaction: discord.Interaction[Any]) -> int:
    channel = interaction.channel
    if isinstance(channel, discord.Thread):
        return channel.parent_id
    if interaction.channel_id is None:
        raise app_commands.NoPrivateMessage
    return interaction.channel_id
