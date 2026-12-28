import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from gurtbot.core.config import get_disabled_features
from gurtbot.core.database import create_engine, create_sessions
from gurtbot.core.discovery import FEATURES_PACKAGE, find_features
from gurtbot.core.errors import handle_interaction_error, new_reference

logger = logging.getLogger(__name__)


class GurtTree(app_commands.CommandTree["GurtBot"]):
    async def on_error(
        self, interaction: discord.Interaction["GurtBot"], error: app_commands.AppCommandError, /
    ) -> None:
        await handle_interaction_error(interaction, error)


class GurtBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        # Must also be turned on in the developer portal, or Discord refuses the connection.
        intents.message_content = True
        super().__init__(
            # A prefix is mandatory, even though on_message below disables text commands.
            command_prefix=commands.when_mentioned,
            help_command=None,
            tree_cls=GurtTree,
            intents=intents,
            allowed_contexts=app_commands.AppCommandContext(guild=True),
            allowed_installs=app_commands.AppInstallationType(guild=True),
        )
        self._engine = create_engine()
        self.sessions = create_sessions(self._engine)
        # Discord's IDs for slash commands, by top-level name. Empty if the sync failed.
        self.command_ids: dict[str, int] = {}
        # Lets a feature hold back other features' automatic replies to a message.
        self.reply_checks: list[Callable[[discord.Message], Awaitable[bool]]] = []
        # Lets features offer random things that people said in a server, with who said them.
        self.saying_sources: list[Callable[[int], Awaitable[Sequence[tuple[int, str]]]]] = []

    async def setup_hook(self) -> None:
        await self.load_features()
        await self.sync_commands()

    async def close(self) -> None:
        await super().close()
        await self._engine.dispose()

    async def load_features(self) -> None:
        features = {name.removeprefix(f"{FEATURES_PACKAGE}."): name for name in find_features()}
        disabled = get_disabled_features()
        for unknown in sorted(disabled - features.keys()):
            logger.warning("DISABLED_FEATURES has an unknown feature: %s", unknown)
        for short_name, name in features.items():
            if short_name in disabled:
                logger.info("Skipped disabled feature %s", name)
                continue
            await self.load_extension(name)
            logger.info("Loaded feature %s", name)

    async def allows_automatic_reply(self, message: discord.Message) -> bool:
        """Return whether features may reply to a message that wasn't a command."""
        for check in self.reply_checks:
            if not await check(message):
                return False
        return True

    async def get_sayings(self, server_id: int) -> Sequence[tuple[int, str]]:
        """Return random things that people said in a server, with who said them."""
        return [saying for source in self.saying_sources for saying in await source(server_id)]

    async def sync_commands(self) -> None:
        try:
            synced = await self.tree.sync()
        except Exception:
            # Discord keeps the previously synced commands, so the bot is still useful.
            logger.exception("Command sync failed; continuing with the existing commands")
        else:
            self.command_ids = {
                command.name: command.id
                for command in synced
                if command.type is discord.AppCommandType.chat_input
            }
            logger.info("Synced %d commands", len(synced))

    async def on_ready(self) -> None:
        logger.info("Connected as %s to %d servers", self.user, len(self.guilds))

    async def on_message(self, message: discord.Message, /) -> None:
        """Skip text command handling; the bot only has slash commands."""

    # Any: events carry arbitrary arguments.
    async def on_error(self, event_method: str, /, *args: Any, **kwargs: Any) -> None:
        logger.exception("Unexpected error %s: event=%s", new_reference(), event_method)
