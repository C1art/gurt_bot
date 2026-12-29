import logging

import discord
from discord.ext import commands

from gurtbot.core.bot import GurtBot
from gurtbot.features.chat.ai import Haiku

logger = logging.getLogger(__name__)

# The most Discord allows in a message.
MAX_MESSAGE_LENGTH = 2000
FAILED = "⚠️"


class Chat(commands.Cog):
    """Sends a message that mentions the bot to the AI and posts the reply."""

    def __init__(self, bot: GurtBot, haiku: Haiku) -> None:
        self._bot = bot
        self._haiku = haiku

    async def cog_load(self) -> None:
        self._bot.reply_checks.append(self.allows_automatic_reply)

    async def cog_unload(self) -> None:
        self._bot.reply_checks.remove(self.allows_automatic_reply)
        await self._haiku.close()

    async def allows_automatic_reply(self, message: discord.Message) -> bool:
        # A mention gets an answer already, so it doesn't need a second one.
        return not self._is_mentioned(message)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        # Ignoring bots, including this one, prevents endless conversations.
        if message.author.bot or message.guild is None or not self._is_mentioned(message):
            return
        # The bot's name on Discord can be anything, and the AI took parts of it for someone's name.
        prompt = message.clean_content.replace(f"@{message.guild.me.display_name}", "@Gurt")
        try:
            async with message.channel.typing():
                reply = await self._haiku.ask(prompt)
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
