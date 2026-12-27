import logging
import math
import secrets
from typing import Any

import discord
from discord import app_commands

logger = logging.getLogger(__name__)


class UserError(Exception):
    """An expected error. Its message is shown to the user and says what to fix."""


def new_reference() -> str:
    return secrets.token_hex(4)


def describe_expected_error(error: Exception) -> str | None:
    """Return the message to show the user, or None if the error is unexpected."""
    match error:
        case UserError():
            return str(error)
        case app_commands.MissingPermissions():
            return f"You need these permissions to do that: {_names(error.missing_permissions)}."
        case app_commands.BotMissingPermissions():
            return f"I need these permissions to do that: {_names(error.missing_permissions)}."
        case app_commands.CommandOnCooldown():
            return f"Slow down. Try again in {math.ceil(error.retry_after)} seconds."
        case app_commands.CheckFailure():
            return "You can't use this command here."
        case _:
            return None


# Any: the handler works for interactions from every client type.
async def handle_interaction_error(interaction: discord.Interaction[Any], error: Exception) -> None:
    if isinstance(error, app_commands.CommandInvokeError):
        error = error.original

    message = describe_expected_error(error)
    if message is None:
        reference = new_reference()
        logger.error(
            "Unexpected error %s: command=%s server=%s user=%s",
            reference,
            interaction.command.qualified_name if interaction.command else None,
            interaction.guild_id,
            interaction.user.id,
            exc_info=error,
        )
        message = f"Something went wrong. If it keeps happening, report this code: `{reference}`"

    try:
        await _reply_privately(interaction, message)
    except discord.HTTPException:
        logger.exception("Could not send an error reply")


async def _reply_privately(interaction: discord.Interaction[Any], message: str) -> None:
    if not interaction.response.is_done():
        await interaction.response.send_message(message, ephemeral=True)
        return

    if interaction.response.type is discord.InteractionResponseType.deferred_channel_message:
        original = await interaction.original_response()
        # The first follow-up to a public "thinking" message would be public too.
        if original.flags.loading and not original.flags.ephemeral:
            await original.delete()
    await interaction.followup.send(message, ephemeral=True)


def _names(permissions: list[str]) -> str:
    return ", ".join(name.replace("_", " ") for name in permissions)
