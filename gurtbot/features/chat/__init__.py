import logging

from gurtbot.core.bot import GurtBot
from gurtbot.core.config import get_anthropic_api_key
from gurtbot.features.chat.admin_cog import GurtAdmin
from gurtbot.features.chat.ai import create_haiku
from gurtbot.features.chat.cog import Gurt
from gurtbot.features.chat.joining import JoinService
from gurtbot.features.chat.memory import MemoryService
from gurtbot.features.chat.memory_cog import GurtMemory
from gurtbot.features.chat.presence_cog import GurtPresence
from gurtbot.features.chat.service import ChatService

logger = logging.getLogger(__name__)


async def setup(bot: GurtBot) -> None:
    api_key = get_anthropic_api_key()
    if api_key is None:
        logger.info("Chat is off because ANTHROPIC_API_KEY is not set")
        return
    ai = create_haiku(api_key)
    memory = MemoryService(bot.sessions, ai, bot.get_sayings)
    service = ChatService(bot.sessions, ai, memory)
    joining = JoinService(bot.sessions)
    await bot.add_cog(Gurt(bot, service, joining, memory, on_unload=ai.close))
    await bot.add_cog(GurtAdmin(service, joining, memory))
    await bot.add_cog(GurtMemory(bot, memory))
    await bot.add_cog(GurtPresence(bot, service, joining))
