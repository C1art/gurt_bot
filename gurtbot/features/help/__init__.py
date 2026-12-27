from gurtbot.core.bot import GurtBot
from gurtbot.features.help.cog import Help


async def setup(bot: GurtBot) -> None:
    await bot.add_cog(Help())
