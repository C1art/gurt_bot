import asyncio
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Self

import discord
from discord import app_commands
from discord.ext import commands

from gurtbot.core.bot import GurtBot
from gurtbot.core.errors import UserError
from gurtbot.core.views import TemporaryView
from gurtbot.features.quotes.models import Quote
from gurtbot.features.quotes.service import (
    MAX_TEXT_LENGTH,
    Limits,
    QuotePage,
    QuoteService,
    SaveResult,
    SourceMessage,
)

LIST_TIMEOUT = 5 * 60
CONFIRM_TIMEOUT = 60
PREVIEW_LENGTH = 80

# The upper bound is the largest number the database column holds.
QuoteNumber = app_commands.Range[int, 1, 2_147_483_647]
Limit = app_commands.Range[int, 0, 10_000]


@dataclass(frozen=True)
class Person:
    label: str
    avatar_url: str | None = None


class Quotes(commands.GroupCog, name="quote", description="Save and look up quotes"):
    def __init__(self, bot: GurtBot, service: QuoteService) -> None:
        self._bot = bot
        self._service = service
        # Context menus can't be declared inside a cog with a decorator.
        self._save_menu = app_commands.ContextMenu(name="Save quote", callback=self.save_message)

    async def cog_load(self) -> None:
        self._bot.tree.add_command(self._save_menu)

    async def cog_unload(self) -> None:
        self._bot.tree.remove_command(self._save_menu.name, type=self._save_menu.type)

    async def save_message(
        self, interaction: discord.Interaction[GurtBot], message: discord.Message
    ) -> None:
        if _is_from_webhook(message):
            raise UserError(
                "That was posted by a webhook, which has no Discord account to credit the quote to."
            )
        result = await self._service.save(
            server_id=_server(interaction).id,
            saver_id=interaction.user.id,
            person_id=message.author.id,
            text=message.content,
            source=SourceMessage(message.channel.id, message.id, message.created_at),
            unlimited=interaction.permissions.administrator,
        )
        await self._show_saved(interaction, result)

    @app_commands.command(description="Save something that was said out loud")
    @app_commands.describe(person="Who said it", text="What they said")
    async def add(
        self,
        interaction: discord.Interaction[GurtBot],
        person: discord.User,
        text: app_commands.Range[str, 1, MAX_TEXT_LENGTH],
    ) -> None:
        result = await self._service.save(
            server_id=_server(interaction).id,
            saver_id=interaction.user.id,
            person_id=person.id,
            text=text,
            unlimited=interaction.permissions.administrator,
        )
        await self._show_saved(interaction, result)

    @app_commands.command(description="Show a random quote")
    @app_commands.describe(person="Only quotes from this person")
    async def random(
        self, interaction: discord.Interaction[GurtBot], person: discord.User | None = None
    ) -> None:
        quote = await self._service.get_random(
            _server(interaction).id, person.id if person else None
        )
        await interaction.response.defer()
        await interaction.edit_original_response(embed=await _look_up_quote(interaction, quote))

    @app_commands.command(description="Show one quote in full")
    @app_commands.describe(number="The quote's number")
    async def show(self, interaction: discord.Interaction[GurtBot], number: QuoteNumber) -> None:
        quote = await self._service.get(_server(interaction).id, number)
        await interaction.response.defer()
        await interaction.edit_original_response(embed=await _look_up_quote(interaction, quote))

    @app_commands.command(description="Show who gets quoted the most")
    async def top(self, interaction: discord.Interaction[GurtBot]) -> None:
        top = await self._service.get_most_quoted(_server(interaction).id)
        await interaction.response.defer()
        people = await _look_up_people(interaction, (person_id for person_id, _ in top))
        lines = [
            f"{rank}. {people[person_id].label}: {count} {'quote' if count == 1 else 'quotes'}"
            for rank, (person_id, count) in enumerate(top, start=1)
        ]
        await interaction.edit_original_response(embed=_embed("Most quoted", "\n".join(lines)))

    @app_commands.command(name="list", description="Browse all quotes, newest first")
    @app_commands.describe(person="Only quotes from this person")
    async def list_quotes(
        self, interaction: discord.Interaction[GurtBot], person: discord.User | None = None
    ) -> None:
        server_id = _server(interaction).id
        person_id = person.id if person else None

        async def load(number: int) -> QuotePage:
            return await self._service.get_page(server_id, number, person_id=person_id)

        await _show_pages(interaction, "Quotes", load)

    @app_commands.command(description="Find quotes containing a word or phrase")
    @app_commands.describe(text="The text to look for")
    async def search(
        self,
        interaction: discord.Interaction[GurtBot],
        text: app_commands.Range[str, 1, 100],
    ) -> None:
        server_id = _server(interaction).id

        async def load(number: int) -> QuotePage:
            return await self._service.get_page(server_id, number, text=text)

        await _show_pages(interaction, "Matching quotes", load)

    async def _show_saved(
        self, interaction: discord.Interaction[GurtBot], result: SaveResult
    ) -> None:
        await interaction.response.defer(ephemeral=result.already_saved)
        embed = await _look_up_quote(interaction, result.quote)
        if result.already_saved:
            await interaction.edit_original_response(
                content="That message is already saved.", embed=embed
            )
        else:
            view = UndoView(interaction, self._service, result.quote)
            await interaction.edit_original_response(embed=embed, view=view)


@app_commands.default_permissions(administrator=True)
class QuoteAdmin(commands.GroupCog, name="quote-admin", description="Manage this server's quotes"):
    def __init__(self, service: QuoteService) -> None:
        self._service = service

    # The default permissions only hide the commands, and servers can override them.
    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        if not interaction.permissions.administrator:
            raise app_commands.MissingPermissions(["administrator"])
        return True

    @app_commands.command(description="Show or change how many quotes each person can save")
    @app_commands.describe(
        daily="Saves per person in any 24 hours; 0 means no limit",
        monthly="Saves per person in any 30 days; 0 means no limit",
    )
    async def limits(
        self,
        interaction: discord.Interaction[GurtBot],
        daily: Limit | None = None,
        monthly: Limit | None = None,
    ) -> None:
        server_id = _server(interaction).id
        if daily is None and monthly is None:
            message = _describe_limits(await self._service.get_limits(server_id))
        else:
            limits = await self._service.set_limits(server_id, daily=daily, monthly=monthly)
            message = f"Limits changed. {_describe_limits(limits)}"
        await interaction.response.send_message(message, ephemeral=True)

    @app_commands.command(name="reset-limits", description="Put both limits back to the defaults")
    async def reset_limits(self, interaction: discord.Interaction[GurtBot]) -> None:
        limits = await self._service.reset_limits(_server(interaction).id)
        await interaction.response.send_message(
            f"Limits reset. {_describe_limits(limits)}", ephemeral=True
        )

    @app_commands.command(
        name="reset-usage", description="Give one person, or everyone, their full allowance again"
    )
    @app_commands.describe(person="Leave empty to reset everyone")
    async def reset_usage(
        self, interaction: discord.Interaction[GurtBot], person: discord.User | None = None
    ) -> None:
        await self._service.reset_usage(_server(interaction).id, person.id if person else None)
        await interaction.response.send_message(
            f"{person.mention if person else 'Everyone'} can save quotes up to the limits again.",
            ephemeral=True,
        )

    @app_commands.command(description="Permanently delete a quote")
    @app_commands.describe(number="The quote's number")
    async def delete(self, interaction: discord.Interaction[GurtBot], number: QuoteNumber) -> None:
        quote = await self._service.get(_server(interaction).id, number)
        await interaction.response.defer(ephemeral=True)
        await interaction.edit_original_response(
            content="Permanently delete this quote?",
            embed=await _look_up_quote(interaction, quote),
            view=DeleteView(interaction, self._service, quote),
        )


class UndoView(TemporaryView):
    def __init__(
        self, interaction: discord.Interaction[GurtBot], service: QuoteService, quote: Quote
    ) -> None:
        super().__init__(interaction, timeout=CONFIRM_TIMEOUT)
        self._service = service
        self._quote = quote

    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        if interaction.user.id != self._quote.saver_id:
            raise UserError("Only the person who saved this quote can undo it.")
        return True

    @discord.ui.button(label="Undo")
    async def undo(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await self._service.delete(self._quote.server_id, self._quote.number)
        self.stop()
        await interaction.response.edit_message(
            content=f"Quote #{self._quote.number} was undone.", embed=None, view=None
        )


class DeleteView(TemporaryView):
    def __init__(
        self, interaction: discord.Interaction[GurtBot], service: QuoteService, quote: Quote
    ) -> None:
        super().__init__(interaction, timeout=CONFIRM_TIMEOUT)
        self._service = service
        self._quote = quote

    @discord.ui.button(label="Delete", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        await self._service.delete(self._quote.server_id, self._quote.number)
        self.stop()
        await interaction.response.edit_message(
            content=f"Quote #{self._quote.number} was deleted.", embed=None, view=None
        )

    @discord.ui.button(label="Cancel")
    async def cancel(self, interaction: discord.Interaction, _: discord.ui.Button[Self]) -> None:
        self.stop()
        await interaction.response.edit_message(
            content=f"Quote #{self._quote.number} was kept.", embed=None, view=None
        )


class PagesView(TemporaryView):
    def __init__(
        self,
        interaction: discord.Interaction[GurtBot],
        title: str,
        load: Callable[[int], Awaitable[QuotePage]],
        page: QuotePage,
    ) -> None:
        super().__init__(interaction, timeout=LIST_TIMEOUT)
        self._title = title
        self._load = load
        self._set_page(page)

    def _set_page(self, page: QuotePage) -> None:
        self._page = page
        self.previous.disabled = page.number == 1
        self.next.disabled = page.number == page.count

    async def _turn_to(self, interaction: discord.Interaction[GurtBot], number: int) -> None:
        await interaction.response.defer()
        self._set_page(await self._load(number))
        await self.display(interaction)

    async def display(self, interaction: discord.Interaction[GurtBot]) -> None:
        embed = await _page_embed(interaction, self._title, self._page)
        await interaction.edit_original_response(embed=embed, view=self)
        self.last_interaction = interaction

    @discord.ui.button(label="Previous")
    async def previous(
        self, interaction: discord.Interaction[GurtBot], _: discord.ui.Button[Self]
    ) -> None:
        await self._turn_to(interaction, self._page.number - 1)

    @discord.ui.button(label="Next")
    async def next(
        self, interaction: discord.Interaction[GurtBot], _: discord.ui.Button[Self]
    ) -> None:
        await self._turn_to(interaction, self._page.number + 1)


async def _show_pages(
    interaction: discord.Interaction[GurtBot],
    title: str,
    load: Callable[[int], Awaitable[QuotePage]],
) -> None:
    page = await load(1)
    await interaction.response.defer(ephemeral=True)
    if page.count > 1:
        await PagesView(interaction, title, load, page).display(interaction)
    else:
        await interaction.edit_original_response(embed=await _page_embed(interaction, title, page))


async def _page_embed(
    interaction: discord.Interaction[GurtBot], title: str, page: QuotePage
) -> discord.Embed:
    people = await _look_up_people(interaction, (quote.person_id for quote in page.quotes))
    lines = [
        f"**#{quote.number}** {people[quote.person_id].label}: {preview(quote.text)}"
        for quote in page.quotes
    ]
    embed = _embed(f"{title} ({page.total})", "\n".join(lines))
    return embed.set_footer(text=f"Page {page.number} of {page.count}")


async def _look_up_quote(interaction: discord.Interaction[GurtBot], quote: Quote) -> discord.Embed:
    people = await _look_up_people(interaction, [quote.person_id])
    return _quote_embed(quote, people[quote.person_id])


def _quote_embed(quote: Quote, person: Person) -> discord.Embed:
    details = [discord.utils.format_dt(quote.said_at, "D"), f"Saved by <@{quote.saver_id}>"]
    if quote.message_id:
        details.append(
            "[Jump to message](https://discord.com/channels/"
            f"{quote.server_id}/{quote.channel_id}/{quote.message_id})"
        )
    embed = _embed(None, f"“{quote.text}”\n— {person.label}\n\n{' · '.join(details)}")
    return embed.set_author(name=f"Quote #{quote.number}", icon_url=person.avatar_url)


def _embed(title: str | None, description: str) -> discord.Embed:
    return discord.Embed(title=title, description=description, color=discord.Color.blurple())


async def _look_up_people(
    interaction: discord.Interaction[GurtBot], person_ids: Iterable[int]
) -> dict[int, Person]:
    ids = list(set(person_ids))
    # Not from the cache: without the members intent it misses people and goes stale.
    members = await _server(interaction).query_members(user_ids=ids, limit=len(ids), cache=False)
    people = {member.id: _describe(member) for member in members}
    former_ids = [person_id for person_id in ids if person_id not in people]
    former = await asyncio.gather(*(_look_up_former(interaction.client, i) for i in former_ids))
    return people | dict(zip(former_ids, former, strict=True))


async def _look_up_former(bot: GurtBot, person_id: int) -> Person:
    try:
        return _describe(bot.get_user(person_id) or await bot.fetch_user(person_id))
    except discord.NotFound:
        return Person("Unknown account")


def _describe(user: discord.User | discord.Member) -> Person:
    # Mentions of people outside the server show up as bare numbers.
    in_server = isinstance(user, discord.Member)
    label = user.mention if in_server else f"@{discord.utils.escape_markdown(user.name)}"
    return Person(label, user.display_avatar.url)


def _describe_limits(limits: Limits) -> str:
    daily = f"{limits.daily} per day" if limits.daily else "no daily limit"
    monthly = f"{limits.monthly} per month" if limits.monthly else "no monthly limit"
    return f"Quotes each person can save: {daily}, {monthly}."


def _is_from_webhook(message: discord.Message) -> bool:
    # A bot's replies to commands also have a webhook ID: that of the bot's application.
    return message.webhook_id is not None and message.webhook_id != message.application_id


def preview(text: str) -> str:
    """Shorten a quote to one line that can't affect the formatting of the lines around it."""
    text = re.sub(r"<a?(:\w+:)\d+>", r"\1", " ".join(text.split()))
    if len(text) > PREVIEW_LENGTH:
        text = f"{text[: PREVIEW_LENGTH - 1].rstrip()}…"
    return discord.utils.escape_markdown(text, ignore_links=False)


def _server(interaction: discord.Interaction[GurtBot]) -> discord.Guild:
    if interaction.guild is None:
        raise app_commands.NoPrivateMessage
    return interaction.guild
