import asyncio
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import app_commands

from gurtbot.core.bot import GurtBot
from gurtbot.core.errors import UserError
from gurtbot.features.tallies.cog import (
    BumpButton,
    ConfirmBumpView,
    Origin,
    Tallies,
    TallyAdmin,
    UndoBumpView,
    suggest_tallies,
    tally_embed,
)
from gurtbot.features.tallies.models import Tally, TallyBump, TallyPost
from gurtbot.features.tallies.service import Bumped, NeedsConfirmation, TallyDetails

NOW = datetime(2026, 3, 12, tzinfo=UTC)


def make_details(count: int = 14, *, bumped: bool = True) -> TallyDetails:
    tally = Tally(
        server_id=10, number=8, name="eating_on_call", count=count, creator_id=1, created_at=NOW
    )
    bump = TallyBump(id=5, server_id=10, tally_number=8, person_id=2, bumped_at=NOW)
    return TallyDetails(tally, bump if bumped else None)


ORIGIN_ID = 100
OTHER_ID = 200


def make_post(message_id: int) -> TallyPost:
    return TallyPost(message_id=message_id, channel_id=5, server_id=10, tally_number=8, used_at=NOW)


BUMPED = Bumped(make_details(), bump_id=5)
NEEDS_CONFIRMATION = NeedsConfirmation(
    TallyBump(id=4, server_id=10, tally_number=8, person_id=3, bumped_at=NOW)
)


def make_service(bump_result: object = BUMPED) -> MagicMock:
    return MagicMock(
        resolve=AsyncMock(return_value=8),
        bump=AsyncMock(return_value=bump_result),
        undo=AsyncMock(return_value=make_details(13)),
        get=AsyncMock(return_value=make_details()),
        set_count=AsyncMock(return_value=make_details(2)),
        rename=AsyncMock(return_value=make_details()),
        delete=AsyncMock(),
        track_post=AsyncMock(),
        forget_post=AsyncMock(),
        get_posts=AsyncMock(return_value=[make_post(ORIGIN_ID), make_post(OTHER_ID)]),
    )


def make_interaction(service: MagicMock | None = None, *, admin: bool = False) -> MagicMock:
    interaction = MagicMock(guild_id=10, channel_id=5, edit_original_response=AsyncMock())
    interaction.user.id = 2
    interaction.permissions = discord.Permissions(administrator=admin)
    interaction.response.defer = AsyncMock()
    interaction.message.id = ORIGIN_ID
    interaction.response.send_message = AsyncMock(return_value=MagicMock(message_id=ORIGIN_ID))
    interaction.response.edit_message = AsyncMock()
    interaction.response.is_done.return_value = False
    interaction.followup.send = AsyncMock(return_value=MagicMock(id=ORIGIN_ID, edit=AsyncMock()))
    interaction.client = MagicMock(spec=GurtBot)
    channel = interaction.client.get_partial_messageable.return_value
    channel.get_partial_message.return_value.edit = AsyncMock()
    if service:
        interaction.client.get_cog.return_value = Tallies(MagicMock(), service)
    return interaction


# Any: replies can contain text, embeds and buttons.
def sent(mock: AsyncMock) -> dict[str, Any]:
    assert mock.await_args is not None
    return dict(mock.await_args.kwargs)


def run_bump(service: MagicMock, interaction: MagicMock) -> None:
    cog = Tallies(MagicMock(), service)
    # Any: the decorated command's callback takes the cog as its first argument.
    callback: Any = cog.bump.callback
    asyncio.run(callback(cog, interaction, "eating"))


def test_bump_command_posts_the_tally_and_privately_offers_undo() -> None:
    interaction = make_interaction()

    run_bump(make_service(), interaction)

    post = sent(interaction.response.send_message)
    assert "ephemeral" not in post
    assert [item.custom_id for item in post["view"].children] == ["tally:bump:8"]
    note = sent(interaction.followup.send)
    assert note["ephemeral"] is True
    assert isinstance(note["view"], UndoBumpView)


def test_bump_command_privately_asks_if_someone_was_just_before() -> None:
    interaction = make_interaction()

    run_bump(make_service(NEEDS_CONFIRMATION), interaction)

    assert interaction.response.send_message.await_args.args[0].startswith("<@3> added one")
    question = sent(interaction.response.send_message)
    assert question["ephemeral"] is True
    assert isinstance(question["view"], ConfirmBumpView)
    interaction.followup.send.assert_not_awaited()


@pytest.mark.parametrize("admin", [True, False])
def test_only_admins_skip_the_cooldown_however_they_add(admin: bool) -> None:
    service = make_service()
    press = make_interaction(service, admin=admin)

    run_bump(service, make_interaction(admin=admin))
    asyncio.run(BumpButton(8).callback(press))

    async def confirm() -> None:
        view = ConfirmBumpView(
            make_interaction(), service, 8, origin=Origin(ORIGIN_ID, AsyncMock())
        )
        await view.confirm.callback(press)

    asyncio.run(confirm())
    assert [call.kwargs["unlimited"] for call in service.bump.await_args_list] == [admin] * 3


def test_button_updates_the_message_it_is_on() -> None:
    service = make_service()
    press = make_interaction(service)

    asyncio.run(BumpButton(8).callback(press))

    service.bump.assert_awaited_once_with(server_id=10, number=8, person_id=2, unlimited=False)
    assert "14 times" in sent(press.edit_original_response)["embed"].description
    assert isinstance(sent(press.followup.send)["view"], UndoBumpView)


def test_button_asks_before_changing_the_message() -> None:
    press = make_interaction(make_service(NEEDS_CONFIRMATION))

    asyncio.run(BumpButton(8).callback(press))

    press.edit_original_response.assert_not_awaited()
    assert isinstance(sent(press.followup.send)["view"], ConfirmBumpView)


def test_button_errors_are_shown_privately() -> None:
    service = make_service()
    service.bump.side_effect = UserError("Too soon.")
    press = make_interaction(service)
    press.response.is_done.return_value = True

    asyncio.run(BumpButton(8).callback(press))

    press.followup.send.assert_awaited_once_with("Too soon.", ephemeral=True)


def test_button_from_before_a_restart_still_works() -> None:
    async def press_old_button() -> AsyncMock:
        bot = GurtBot()
        await bot.load_features()
        cog = bot.get_cog("tally")
        assert isinstance(cog, Tallies)
        bump = AsyncMock(return_value=BUMPED)
        cog.service.bump = bump
        cog.service.track_post = AsyncMock()
        cog.service.get_posts = AsyncMock(return_value=[])

        press = make_interaction()
        press.client = bot
        press.data = {"custom_id": "tally:bump:8", "component_type": 2}
        button = discord.ui.Button[discord.ui.View](label="+1", custom_id="tally:bump:8")
        row = {"type": 1, "id": 1, "components": [button.to_component_dict() | {"id": 2}]}
        press.message.components = [discord.ActionRow(row)]  # type: ignore[arg-type]  # raw payload
        press.message.flags.components_v2 = False

        # Private, but it's the entry point discord.py uses for every button press.
        bot._connection._view_store.dispatch_view(2, "tally:bump:8", press)  # pyright: ignore[reportPrivateUsage]
        await asyncio.sleep(0.05)
        return bump

    asyncio.run(press_old_button()).assert_awaited_once_with(
        server_id=10, number=8, person_id=2, unlimited=False
    )


@pytest.mark.parametrize("from_button", [True, False])
def test_confirming_counts_and_shows_the_result(from_button: bool) -> None:
    service = make_service()
    press = make_interaction()
    edit_post = AsyncMock()

    async def confirm() -> None:
        view = ConfirmBumpView(
            make_interaction(),
            service,
            8,
            origin=Origin(ORIGIN_ID, edit_post) if from_button else None,
        )
        await view.confirm.callback(press)

    asyncio.run(confirm())

    assert sent(service.bump)["confirmed"] is True
    assert isinstance(sent(press.edit_original_response)["view"], UndoBumpView)
    assert edit_post.await_count == int(from_button)
    assert press.followup.send.await_count == int(not from_button)


@pytest.mark.parametrize("post_deleted", [False, True])
def test_undo_updates_the_public_message(post_deleted: bool) -> None:
    service = make_service()
    press = make_interaction()
    gone = discord.NotFound(MagicMock(status=404), "Unknown Message") if post_deleted else None
    edit_post = AsyncMock(side_effect=gone)

    async def undo() -> None:
        await UndoBumpView(
            make_interaction(), service, BUMPED, Origin(ORIGIN_ID, edit_post)
        ).undo.callback(press)

    asyncio.run(undo())

    service.undo.assert_awaited_once_with(10, 8, 5)
    assert "13 times" in sent(edit_post)["embed"].description


def test_expired_undo_is_removed_from_the_note_not_the_tally() -> None:
    source = make_interaction()
    note = MagicMock(edit=AsyncMock())

    async def expire() -> None:
        view = UndoBumpView(source, make_service(), BUMPED, Origin(ORIGIN_ID, AsyncMock()))
        view.note = note
        await view.on_timeout()

    asyncio.run(expire())

    note.edit.assert_awaited_once_with(view=None)
    source.edit_original_response.assert_not_awaited()


def updated_posts(interaction: MagicMock) -> list[int]:
    channel = interaction.client.get_partial_messageable.return_value
    return [call.args[0] for call in channel.get_partial_message.call_args_list]


def edit_of(interaction: MagicMock) -> AsyncMock:
    channel = interaction.client.get_partial_messageable.return_value
    return channel.get_partial_message.return_value.edit


def test_counting_updates_the_other_messages_showing_the_tally() -> None:
    service = make_service()
    command = make_interaction()
    press = make_interaction(service)
    confirm = make_interaction()
    undo = make_interaction()
    origin = Origin(ORIGIN_ID, AsyncMock())

    run_bump(service, command)
    asyncio.run(BumpButton(8).callback(press))

    async def use_notes() -> None:
        await ConfirmBumpView(press, service, 8, origin).confirm.callback(confirm)
        await UndoBumpView(press, service, BUMPED, origin).undo.callback(undo)

    asyncio.run(use_notes())

    for interaction in (command, press, confirm, undo):
        assert updated_posts(interaction) == [OTHER_ID]


def test_other_messages_show_what_was_counted_in_the_meantime() -> None:
    service = make_service()
    service.get.return_value = make_details(15)
    interaction = make_interaction()

    run_bump(service, interaction)

    assert "15 times" in sent(edit_of(interaction))["embed"].description


@pytest.mark.parametrize("name", ["set", "rename"])
def test_admin_changes_update_every_message_showing_the_tally(name: str) -> None:
    service = make_service()
    interaction = make_interaction(admin=True)
    cog = TallyAdmin(service)
    # Any: the decorated commands' callbacks take the cog as their first argument.
    set_count: Any = cog.set_count.callback
    rename: Any = cog.rename.callback

    if name == "set":
        service.get.return_value = make_details(2)
        asyncio.run(set_count(cog, interaction, "8", 2))
        assert "2 times" in sent(edit_of(interaction))["embed"].description
    else:
        asyncio.run(rename(cog, interaction, "8", "new"))

    assert updated_posts(interaction) == [ORIGIN_ID, OTHER_ID]


def test_deleting_a_tally_marks_its_messages_and_removes_the_button() -> None:
    service = make_service()
    interaction = make_interaction(admin=True)
    cog = TallyAdmin(service)
    callback: Any = cog.delete.callback

    async def delete() -> None:
        await callback(cog, interaction, "8")
        service.delete.assert_not_awaited()
        view = sent(interaction.response.send_message)["view"]
        await view.confirm.callback(make_interaction())

    asyncio.run(delete())

    service.delete.assert_awaited_once_with(10, 8)
    assert updated_posts(interaction) == [ORIGIN_ID, OTHER_ID]
    changes = sent(edit_of(interaction))
    assert changes["embed"].description == "This tally was deleted."
    assert changes["view"] is None


@pytest.mark.parametrize(("error", "status"), [(discord.NotFound, 404), (discord.Forbidden, 403)])
def test_messages_that_cannot_be_updated_do_not_fail_the_command(
    error: type[discord.HTTPException], status: int, caplog: pytest.LogCaptureFixture
) -> None:
    service = make_service()
    interaction = make_interaction(admin=True)
    edit_of(interaction).side_effect = error(MagicMock(status=status), "Missing")
    cog = TallyAdmin(service)
    callback: Any = cog.set_count.callback

    asyncio.run(callback(cog, interaction, "8", 2))

    assert service.forget_post.await_count == (2 if status == 404 else 0)
    assert ("Could not update a tally's message" in caplog.text) is (status == 403)


def test_posted_and_pressed_messages_are_remembered() -> None:
    service = make_service()

    run_bump(service, make_interaction())
    asyncio.run(BumpButton(8).callback(make_interaction(service)))

    expected = {"server_id": 10, "number": 8, "channel_id": 5, "message_id": ORIGIN_ID}
    assert [call.kwargs for call in service.track_post.await_args_list] == [expected] * 2


def test_suggestions_show_names_and_counts_and_submit_the_number() -> None:
    service = make_service()
    service.suggest = AsyncMock(return_value=[make_details().tally])

    choices = asyncio.run(suggest_tallies(make_interaction(service), "eat"))

    assert [(choice.name, choice.value) for choice in choices] == [("#8 eating_on_call (14)", "8")]


def test_embed_describes_the_count() -> None:
    embed = tally_embed(make_details())
    assert embed.title == r"eating\_on\_call"
    assert embed.description == "**14 times** · last one <t:1773273600:R>, added by <@2>"
    assert tally_embed(make_details(1, bumped=False)).description == "**1 time**"


def test_admin_commands_are_hidden_and_checked() -> None:
    async def load() -> GurtBot:
        bot = GurtBot()
        await bot.load_features()
        return bot

    command = asyncio.run(load()).tree.get_command("tally-admin")
    assert command is not None
    assert command.default_permissions == discord.Permissions(administrator=True)
    with pytest.raises(app_commands.MissingPermissions):
        asyncio.run(TallyAdmin(MagicMock()).interaction_check(make_interaction()))
