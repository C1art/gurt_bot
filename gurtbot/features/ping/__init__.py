from gurtbot.core.bot import GurtBot
from gurtbot.features.ping.cog import Ping


async def setup(bot: GurtBot) -> None:
    await bot.add_cog(Ping())
