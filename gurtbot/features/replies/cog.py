import logging

import discord
from discord.ext import commands

from gurtbot.features.replies.service import ReplyService

logger = logging.getLogger(__name__)


class Replies(commands.Cog):
    def __init__(self, service: ReplyService) -> None:
        self._service = service

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        # Ignoring bots, including this one, prevents endless conversations.
        if message.author.bot or message.guild is None:
            return
        reply = self._service.get_reply(message.channel.id, message.content)
        if reply is None:
            return
        try:
            await message.channel.send(reply)
        except discord.Forbidden:
            logger.warning(
                "Not allowed to send messages: server=%s channel=%s",
                message.guild.id,
                message.channel.id,
            )
