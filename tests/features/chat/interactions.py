"""Stand-ins for people using Gurt's commands and buttons."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord

from gurtbot.features.chat.memory import MemoryPage
from gurtbot.features.chat.recall import Memory


def make_interaction() -> MagicMock:
    interaction = MagicMock()
    interaction.guild.id = 10
    interaction.user.id = 2
    interaction.permissions = discord.Permissions(administrator=True)
    interaction.response.send_message = AsyncMock()
    interaction.response.edit_message = AsyncMock()
    interaction.response.send_modal = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    interaction.followup.send = AsyncMock()
    return interaction


# Any: a panel can show text, embeds and buttons.
def shown(interaction: MagicMock) -> dict[str, Any]:
    return interaction.edit_original_response.await_args.kwargs


def labels(interaction: MagicMock) -> list[str]:
    """Return the buttons and menus below a panel."""
    view = shown(interaction)["view"]
    return [getattr(item, "label", None) or item.placeholder for item in view.children]


def make_page() -> MemoryPage:
    now = datetime(2026, 1, 10, 19, tzinfo=UTC)
    note = Memory(3, "<@2> puts *milk* in soup", None, now, now, {2: "sam"})
    laugh = Memory(4, "is soup a drink", "no", now, now, {2: "sam"})
    return MemoryPage([laugh, note], 2, 1, 1)
