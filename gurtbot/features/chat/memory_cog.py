import logging

import discord
from discord.ext import commands, tasks

from gurtbot.core.bot import GurtBot
from gurtbot.features.chat.cog import read_messages
from gurtbot.features.chat.memory import MemoryService
from gurtbot.features.chat.models import ChatVisit

logger = logging.getLogger(__name__)

# More than what fits in a request, because some messages are left out.
HISTORY_LENGTH = 300


class GurtMemory(commands.Cog):
    """Notices laughs and writes notes once a chat is over."""

    def __init__(self, bot: GurtBot, memory: MemoryService) -> None:
        self._bot = bot
        self._memory = memory

    async def cog_unload(self) -> None:
        self.write_notes.cancel()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        # Discord can send this event more than once.
        if not self.write_notes.is_running():
            self.write_notes.start()

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.member is None or payload.member.bot:
            return
        await self._memory.add_reaction(payload.message_id, payload.user_id, payload.emoji.name)

    @tasks.loop(minutes=1)
    async def write_notes(self) -> None:
        # An error that gets out of here would end the loop for good.
        try:
            visits = await self._memory.list_due_visits()
        except Exception:
            logger.exception("Could not look for chats to write notes about")
            return
        for visit in visits:
            try:
                await self._finish(visit)
            except Exception:
                logger.exception("Could not write notes: channel=%s", visit.channel_id)

    async def _finish(self, visit: ChatVisit) -> None:
        me = self._bot.user
        if me is None:
            return
        try:
            channel = self._bot.get_channel(visit.channel_id) or await self._bot.fetch_channel(
                visit.channel_id
            )
            if not isinstance(channel, discord.abc.Messageable):
                await self._memory.drop_visit(visit.channel_id)
                return
            start, end = self._memory.get_time(visit)
            history = [
                message
                async for message in channel.history(
                    limit=HISTORY_LENGTH, after=start, before=end, oldest_first=False
                )
            ]
        except (discord.NotFound, discord.Forbidden):
            logger.info("Can't read a chat anymore: channel=%s", visit.channel_id)
            await self._memory.drop_visit(visit.channel_id)
            return
        await self._memory.finish_visit(visit, read_messages(history[::-1], me), me.id)
