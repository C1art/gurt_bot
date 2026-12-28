from gurtbot.core.bot import GurtBot
from gurtbot.features.replies.cog import Replies
from gurtbot.features.replies.service import ReplyService


async def setup(bot: GurtBot) -> None:
    await bot.add_cog(Replies(bot, ReplyService()))
