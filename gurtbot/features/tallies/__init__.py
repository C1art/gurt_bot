from gurtbot.core.bot import GurtBot
from gurtbot.features.tallies.cog import Tallies, TallyAdmin
from gurtbot.features.tallies.service import TallyService


async def setup(bot: GurtBot) -> None:
    service = TallyService(bot.sessions)
    await bot.add_cog(Tallies(bot, service))
    await bot.add_cog(TallyAdmin(service))
