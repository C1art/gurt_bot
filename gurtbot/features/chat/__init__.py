import logging

from gurtbot.core.bot import GurtBot
from gurtbot.core.config import get_anthropic_api_key
from gurtbot.features.chat.ai import create_haiku
from gurtbot.features.chat.cog import Chat
from gurtbot.features.chat.service import ChatService

logger = logging.getLogger(__name__)


async def setup(bot: GurtBot) -> None:
    api_key = get_anthropic_api_key()
    if api_key is None:
        logger.info("Chat is off because ANTHROPIC_API_KEY is not set")
        return
    haiku = create_haiku(api_key)
    await bot.add_cog(Chat(bot, ChatService(haiku), on_unload=haiku.close))
