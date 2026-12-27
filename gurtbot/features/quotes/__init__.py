from gurtbot.core.bot import GurtBot
from gurtbot.features.quotes.cog import QuoteAdmin, Quotes
from gurtbot.features.quotes.service import QuoteService


async def setup(bot: GurtBot) -> None:
    service = QuoteService(bot.sessions)
    await bot.add_cog(Quotes(bot, service))
    await bot.add_cog(QuoteAdmin(service))
