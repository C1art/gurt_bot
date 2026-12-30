import logging
import sys

import discord

from gurtbot.core.bot import GurtBot
from gurtbot.core.config import ConfigError, get_discord_token
from gurtbot.core.log import setup_logging
from gurtbot.core.version import get_version

logger = logging.getLogger("gurtbot")


def main() -> int:
    setup_logging()
    try:
        logger.info("Starting GurtBot %s", get_version())
        GurtBot().run(get_discord_token(), log_handler=None)
    except ConfigError as error:
        logger.error("%s", error)
        return 1
    except discord.LoginFailure:
        logger.error("Discord rejected DISCORD_TOKEN. Check that it is your bot's current token.")
        return 1
    except discord.PrivilegedIntentsRequired:
        logger.error(
            "Discord refused the connection. Turn on Message Content Intent and Server Members "
            "Intent on the Bot page of your application at "
            "https://discord.com/developers/applications."
        )
        return 1
    except Exception:
        logger.exception("The bot stopped because of an unexpected error")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
