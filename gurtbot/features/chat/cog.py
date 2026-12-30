import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace

import discord
from discord.ext import commands

from gurtbot.core.bot import GurtBot
from gurtbot.features.chat.service import ChatMessage, ChatService

logger = logging.getLogger(__name__)

# The most Discord allows in a message.
MAX_MESSAGE_LENGTH = 2000
FAILED = "⚠️"
# How many messages before the mention the AI sees.
HISTORY_LENGTH = 20


class Chat(commands.Cog):
    """Sends a message that mentions the bot to the AI, with the chat before it, and replies."""

    def __init__(
        self, bot: GurtBot, service: ChatService, on_unload: Callable[[], Awaitable[None]]
    ) -> None:
        self._bot = bot
        self._service = service
        self._on_unload = on_unload

    async def cog_load(self) -> None:
        self._bot.reply_checks.append(self.allows_automatic_reply)

    async def cog_unload(self) -> None:
        self._bot.reply_checks.remove(self.allows_automatic_reply)
        await self._on_unload()

    async def allows_automatic_reply(self, message: discord.Message) -> bool:
        # A mention gets an answer already, so it doesn't need a second one.
        return not self._is_mentioned(message)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        # Ignoring bots, including this one, prevents endless conversations.
        if message.author.bot or message.guild is None or not self._is_mentioned(message):
            return
        try:
            async with message.channel.typing():
                history = message.channel.history(limit=HISTORY_LENGTH, before=message)
                newest_first = [
                    _read(found)
                    async for found in history
                    # Others are notices from Discord, such as someone joining, or have no text.
                    if found.type in (discord.MessageType.default, discord.MessageType.reply)
                    and found.content
                ]
                reply = await self._service.respond(newest_first[::-1], _read(message))
            if reply is None:
                await message.add_reaction(FAILED)
                return
            await message.reply(
                reply[:MAX_MESSAGE_LENGTH], allowed_mentions=discord.AllowedMentions.none()
            )
        except discord.HTTPException as error:
            # Usually a missing permission, or the message was deleted in the meantime.
            logger.warning(
                "Could not answer a mention: server=%s channel=%s: %s",
                message.guild.id,
                message.channel.id,
                error,
            )

    def _is_mentioned(self, message: discord.Message) -> bool:
        # Unlike message.mentions, this leaves out replies without a mention in their text.
        return self._bot.user is not None and self._bot.user.id in message.raw_mentions


def _read(message: discord.Message) -> ChatMessage:
    replied_to = message.reference.resolved if message.reference else None
    if message.type != discord.MessageType.reply or not isinstance(replied_to, discord.Message):
        # Not a reply, or to a message that was deleted.
        return _read_text(message)
    return replace(_read_text(message), replied_to=_read_text(replied_to))


def _read_text(message: discord.Message) -> ChatMessage:
    text, name, is_gurt = message.clean_content, message.author.display_name, False
    if message.guild:
        me = message.guild.me
        # The bot's name on Discord can be anything, and the AI took parts of it for a person.
        text = text.replace(f"@{me.display_name}", "@Gurt")
        is_gurt = message.author.id == me.id
    # On one line, so nobody can fake messages from other people.
    return ChatMessage("Gurt" if is_gurt else name, " ".join(text.split()), is_gurt)
