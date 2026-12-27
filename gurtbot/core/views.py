import logging
from typing import Any

import discord

from gurtbot.core.errors import handle_interaction_error

logger = logging.getLogger(__name__)


class TemporaryView(discord.ui.View):
    """Buttons that are removed when they expire and report errors like commands do."""

    # Any: works for interactions from every client type.
    def __init__(self, interaction: discord.Interaction[Any], *, timeout: float) -> None:
        super().__init__(timeout=timeout)
        # Discord only allows edits for 15 minutes after an interaction, so views that
        # stay in use must replace this with the latest one.
        self.last_interaction = interaction

    async def on_error(
        self,
        interaction: discord.Interaction[Any],
        error: Exception,
        item: discord.ui.Item[Any],
        /,
    ) -> None:
        await handle_interaction_error(interaction, error)

    async def on_timeout(self) -> None:
        try:
            await self.last_interaction.edit_original_response(view=None)
        except discord.HTTPException as error:
            # Usually the message was deleted or dismissed.
            logger.info("Could not remove expired buttons: %s", error)
