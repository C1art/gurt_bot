import logging

import discord
from discord.ext import commands, tasks

from gurtbot.core.bot import GurtBot
from gurtbot.features.chat.joining import JoinService
from gurtbot.features.chat.service import ChatService

logger = logging.getLogger(__name__)


class GurtPresence(commands.Cog):
    """Shows the bot as idle while Gurt only answers pings."""

    def __init__(self, bot: GurtBot, service: ChatService, joining: JoinService) -> None:
        self._bot = bot
        self._service = service
        self._joining = joining
        self._shown: discord.Status | None = None

    async def cog_unload(self) -> None:
        self.show_status.cancel()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        # Sent for every new connection, and each of those starts out as online.
        self._shown = None
        if not self.show_status.is_running():
            self.show_status.start()

    @commands.Cog.listener()
    async def on_resumed(self) -> None:
        # A status that was sent while the connection was breaking off may have been lost.
        self._shown = None

    @tasks.loop(seconds=30)
    async def show_status(self) -> None:
        # An error that gets out of here would end the loop for good.
        try:
            status = await self._get_status()
            if status != self._shown:
                await self._bot.change_presence(status=status)
                self._shown = status
                logger.info("Showing the bot as %s in %s servers", status, len(self._bot.guilds))
        except (ConnectionError, discord.ConnectionClosed):
            logger.info("Not connected to Discord, so the status will be updated later")
        except Exception:
            logger.exception("Could not update the bot's status")

    async def _get_status(self) -> discord.Status:
        servers = [guild.id for guild in self._bot.guilds if await self._service.is_on(guild.id)]
        # Without chatting, the bot has no offline times to show.
        if not servers or await self._joining.is_online_anywhere(servers):
            return discord.Status.online
        return discord.Status.idle
