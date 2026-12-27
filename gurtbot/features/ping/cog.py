import discord
from discord import app_commands
from discord.ext import commands


class Ping(commands.Cog):
    @app_commands.command(description="Check that the bot is responding")
    async def ping(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message("Pong!")
