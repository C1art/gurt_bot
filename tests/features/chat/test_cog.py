import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from gurtbot.core.bot import GurtBot
from gurtbot.core.errors import UserError
from gurtbot.features.chat import cog as cog_module
from gurtbot.features.chat.cog import (
    Gurt,
    MemoryPanel,
    MePanel,
    WakeView,
    describe_channels,
    read_text,
)
from gurtbot.features.chat.memory import PAGE_SIZE, MemoryPage
from gurtbot.features.chat.recall import Memory
from gurtbot.features.chat.scoring import Cue
from gurtbot.features.chat.service import (
    NOTHING,
    ChannelState,
    ChatService,
    Reply,
    Usage,
)
from tests.features.chat.interactions import labels, make_interaction, make_page, shown

ME = MagicMock(id=99, display_name="GurtBot Dev")


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(cog_module, "WAIT_SECONDS", 0)
    monkeypatch.setattr(cog_module, "MAX_TYPING_SECONDS", 0)
    yield


# Any: a message can be given any attribute.
def make_message(id: int = 1, text: str = "hey", **details: Any) -> MagicMock:
    message = MagicMock(
        spec=discord.Message,
        id=id,
        clean_content=text,
        type=discord.MessageType.default,
        mentions=[ME],
        webhook_id=None,
        reference=None,
        stickers=[],
        attachments=[],
    )
    message.author = MagicMock(id=2, bot=False, display_name="sam")
    message.guild = MagicMock(id=10)
    message.channel = MagicMock(id=5, last_message_id=id)
    message.channel.send = AsyncMock(return_value=MagicMock(id=100))
    message.reply = AsyncMock(return_value=MagicMock(id=100))
    message.add_reaction = AsyncMock()
    message.configure_mock(**details)
    set_history(message, message)
    return message


def set_history(message: MagicMock, *newest_first: MagicMock) -> None:
    async def history(*, limit: int) -> AsyncIterator[MagicMock]:
        for found in newest_first[:limit]:
            yield found

    message.channel.history = history


def make_reply_to(author: MagicMock, **details: Any) -> MagicMock:
    replied_to = make_message(7, "earlier", author=author)
    return make_message(
        type=discord.MessageType.reply, reference=MagicMock(resolved=replied_to), **details
    )


def make_cog(
    reply: Reply = NOTHING,
    *,
    can_answer: bool = True,
    joins: bool = False,
    is_talking: bool = False,
) -> tuple[Gurt, MagicMock]:
    service = MagicMock(
        respond=AsyncMock(return_value=reply),
        can_answer=AsyncMock(return_value=can_answer),
        get_channel_state=AsyncMock(return_value=ChannelState()),
    )
    joining = MagicMock(should_join=AsyncMock(return_value=joins), note_reply=AsyncMock())
    joining.is_talking.return_value = is_talking
    service.joining = joining
    service.memory = MagicMock(note_visit=AsyncMock())
    return Gurt(MagicMock(user=ME), service, joining, service.memory, AsyncMock()), service


def test_commands_are_registered_and_admin_ones_are_hidden(
    load_bot: Callable[[], GurtBot],
) -> None:
    # Any: Discord's command payloads are nested JSON.
    tree = load_bot().tree
    payloads: dict[str, dict[str, Any]] = {
        command.name: command.to_dict(tree) for command in tree.get_commands()
    }

    assert {option["name"] for option in payloads["gurt"]["options"]} == {
        "quiet",
        "channels",
        "me",
    }
    assert {option["name"] for option in payloads["gurt-admin"]["options"]} == {
        "status",
        "reset-usage",
        "toggle-channel",
        "personality",
        "memories",
    }
    assert payloads["gurt-admin"]["default_member_permissions"] == 8


def test_without_a_key_only_chat_is_off(
    load_bot: Callable[[], GurtBot],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")

    names = {command.name for command in load_bot().tree.get_commands()}

    assert "quote" in names
    assert not names & {"gurt", "gurt-admin"}
    assert "Chat is off because ANTHROPIC_API_KEY is not set" in caplog.text


def test_mentions_and_replies_to_gurt_get_an_answer() -> None:
    someone = MagicMock(id=3, bot=False, display_name="alex")
    for message, answered in [
        (make_message(), True),
        (make_message(mentions=[]), False),
        (make_reply_to(ME, mentions=[]), True),
        (make_reply_to(someone, mentions=[]), False),
        (make_message(author=MagicMock(bot=True)), False),
        (make_message(webhook_id=1), False),
        (make_message(guild=None), False),
        (make_message(type=discord.MessageType.pins_add), False),
    ]:
        cog, _ = make_cog(Reply("no", "💀"))
        asyncio.run(cog.on_message(message))

        assert message.channel.send.await_count == answered
        assert message.add_reaction.await_count == answered


def test_reply_cannot_ping_anyone() -> None:
    message = make_message()

    asyncio.run(make_cog(Reply("@everyone hi"))[0].on_message(message))

    allowed = message.channel.send.await_args.kwargs["allowed_mentions"]
    assert allowed.to_dict() == discord.AllowedMentions.none().to_dict()


def test_nothing_shows_when_gurt_stays_silent() -> None:
    message = make_message()

    asyncio.run(make_cog(NOTHING)[0].on_message(message))

    message.channel.typing.assert_not_called()
    message.channel.send.assert_not_awaited()
    message.add_reaction.assert_not_awaited()


def test_nothing_is_read_where_gurt_may_not_answer() -> None:
    cog, service = make_cog(can_answer=False)

    asyncio.run(cog.on_message(make_message()))

    service.respond.assert_not_awaited()


def test_threads_use_the_settings_of_their_channel() -> None:
    message = make_message()
    history = message.channel.history
    message.channel = MagicMock(spec=discord.Thread, id=50, parent_id=5, history=history)
    cog, service = make_cog()

    asyncio.run(cog.on_message(message))

    service.can_answer.assert_awaited_once_with(10, 5, 2)
    assert service.respond.await_args.kwargs["channel_id"] == 5


def test_messages_during_an_answer_get_one_combined_answer() -> None:
    first, second, third = make_message(1), make_message(2), make_message(3)
    cog, service = make_cog()

    async def respond(**details: int) -> Reply:
        if details["target_id"] == 1:
            await cog.on_message(second)
            await cog.on_message(third)
        return NOTHING

    service.respond.side_effect = respond
    asyncio.run(cog.on_message(first))

    assert [call.kwargs["target_id"] for call in service.respond.await_args_list] == [1, 3]


@pytest.mark.parametrize("joins", [True, False])
def test_name_without_a_ping_only_sometimes_gets_an_answer(joins: bool) -> None:
    message = make_message(text="gurt you up?", mentions=[])
    cog, service = make_cog(Reply("no"), joins=joins)

    asyncio.run(cog.on_message(message))

    assert message.channel.send.await_count == joins
    if joins:
        assert service.respond.await_args.kwargs["cue"] is Cue.NAME
        service.joining.note_reply.assert_awaited_once_with(10, 5, 2, Cue.NAME)


def test_ordinary_messages_are_only_heard() -> None:
    cog, service = make_cog(joins=True)

    asyncio.run(cog.on_message(make_message(mentions=[])))

    service.joining.hear.assert_called_once_with(5, 2)
    service.can_answer.assert_not_awaited()
    service.respond.assert_not_awaited()


@pytest.mark.parametrize("joins", [True, False])
def test_conversation_can_go_on_without_the_name(joins: bool) -> None:
    message = make_message(text="what", mentions=[])
    cog, service = make_cog(Reply("no"), joins=joins, is_talking=True)

    asyncio.run(cog.on_message(message))

    assert message.channel.send.await_count == joins
    assert service.joining.should_join.await_args.kwargs["is_to_someone_else"] is False
    if joins:
        assert service.respond.await_args.kwargs["cue"] is Cue.FOLLOW_UP
        service.joining.note_reply.assert_awaited_once_with(10, 5, 2, Cue.FOLLOW_UP)


def test_message_that_mentions_someone_else_is_to_them() -> None:
    message = make_message(text="@alex what", mentions=[MagicMock(id=3)])
    cog, service = make_cog(is_talking=True)

    asyncio.run(cog.on_message(message))

    assert service.joining.should_join.await_args.kwargs["is_to_someone_else"] is True


def test_silence_does_not_count_as_a_reply() -> None:
    cog, service = make_cog(NOTHING)

    asyncio.run(cog.on_message(make_message()))

    service.joining.note_reply.assert_not_awaited()


def test_joining_in_never_replaces_a_ping() -> None:
    ping, by_name = make_message(1), make_message(2, "gurt you up?", mentions=[])
    cog, service = make_cog(joins=True)

    async def respond(**_: object) -> Reply:
        await cog.on_message(by_name)
        return NOTHING

    service.respond.side_effect = respond
    asyncio.run(cog.on_message(ping))

    assert [call.kwargs["target_id"] for call in service.respond.await_args_list] == [1]


def test_history_is_oldest_first_and_uses_gurts_short_name() -> None:
    message = make_reply_to(ME)
    set_history(message, message, make_message(4, "", author=ME), make_message(3, "a", author=ME))
    cog, service = make_cog()

    asyncio.run(cog.on_message(message))

    details = service.respond.await_args.kwargs
    assert [(found.id, found.name) for found in details["messages"]] == [(3, "Gurt"), (1, "sam")]
    assert details["messages"][1].reply_to == "Gurt"
    assert [found.id for found in details["earlier"]] == [7]


def test_missing_permission_is_logged_and_does_not_block_the_channel(
    caplog: pytest.LogCaptureFixture,
) -> None:
    message = make_message()
    message.channel.send.side_effect = discord.Forbidden(MagicMock(status=403), "Missing Access")
    cog, _ = make_cog(Reply("no"))

    asyncio.run(cog.on_message(message))
    asyncio.run(cog.on_message(message))

    assert caplog.text.count("Not allowed to chat: server=10 channel=5") == 2


def test_problem_with_one_message_does_not_lose_the_next() -> None:
    first, second = make_message(1), make_message(2)
    cog, service = make_cog()

    async def respond(**details: int) -> Reply:
        if details["target_id"] == 1:
            await cog.on_message(second)
        return Reply("no")

    # Happens if the message was deleted in the meantime.
    first.channel.send.side_effect = discord.HTTPException(MagicMock(status=400), "Unknown message")
    service.respond.side_effect = respond
    asyncio.run(cog.on_message(first))

    second.channel.send.assert_awaited_once()


@pytest.mark.parametrize(
    "error",
    [
        discord.Forbidden(MagicMock(status=403), "Missing Access"),
        discord.HTTPException(MagicMock(status=400), "Unknown Emoji"),
    ],
)
def test_text_is_still_posted_if_reacting_fails(error: discord.HTTPException) -> None:
    message = make_message()
    message.add_reaction.side_effect = error

    asyncio.run(make_cog(Reply("no", "💀"))[0].on_message(message))

    message.channel.send.assert_awaited_once()


@pytest.mark.parametrize(
    ("state", "mentioned", "allowed"),
    [
        (ChannelState(), False, True),
        (ChannelState(), True, False),
        (ChannelState(is_on=False), False, False),
        (ChannelState(is_quiet=True), False, False),
    ],
)
def test_other_automatic_replies_follow_the_channel(
    state: ChannelState, mentioned: bool, allowed: bool
) -> None:
    cog, service = make_cog()
    service.get_channel_state.return_value = state
    message = make_message(mentions=[ME] if mentioned else [])

    assert asyncio.run(cog.allows_automatic_reply(message)) is allowed


def test_message_text_includes_what_was_attached() -> None:
    message = make_message(text="look <:gurt:123>")
    sticker = MagicMock()
    sticker.name = "wave"
    message.stickers = [sticker]
    message.attachments = [MagicMock(content_type="image/png"), MagicMock(content_type=None)]

    assert read_text(message) == "look :gurt: [sticker: wave] [image] [file]"


def test_channel_overview_hides_what_the_person_cannot_see() -> None:
    server = MagicMock()
    person = MagicMock(spec=discord.Member)

    def make_channel(id: int, *, visible: bool = True, usable: bool = True) -> MagicMock:
        permissions = {
            person: discord.Permissions(view_channel=visible),
            server.me: discord.Permissions.all() if usable else discord.Permissions.none(),
        }
        channel = MagicMock(spec=discord.TextChannel, id=id, mention=f"<#{id}>")
        channel.permissions_for = permissions.__getitem__
        return channel

    server.channels = [
        make_channel(1),
        make_channel(2),
        make_channel(3, usable=False),
        make_channel(4, visible=False),
        make_channel(5),
        MagicMock(spec=discord.CategoryChannel),
    ]
    states = {2: ChannelState(is_on=False), 5: ChannelState(is_quiet=True)}
    embed = describe_channels(server, person, states)

    assert {field.name: field.value for field in embed.fields} == {
        "Can talk": "<#1>",
        "Quiet for now": "<#5>",
        "Turned off by an admin": "<#2>",
        "Missing Discord permissions": "<#3>",
    }


@pytest.mark.parametrize(
    ("ready", "is_server_out", "is_budget_used_up", "expected"),
    [
        (3, False, False, "You can get **3** right now."),
        (0, False, False, "your next one is ready at <t:1768075200:t>."),
        (3, True, False, "This whole server is out of replies until <t:1768078800:t>."),
        (3, True, True, "monthly budget is used up"),
    ],
)
def test_usage_is_shown_privately(
    ready: int, is_server_out: bool, is_budget_used_up: bool, expected: str
) -> None:
    now = datetime(2026, 1, 10, 19, tzinfo=UTC)
    usage = Usage(
        used_today=5,
        ready=ready,
        next_at=now + timedelta(hours=1),
        resets_at=now + timedelta(hours=15),
        server_next_at=now + timedelta(hours=2) if is_server_out else None,
        is_budget_used_up=is_budget_used_up,
    )
    service = MagicMock(
        get_usage=AsyncMock(return_value=usage), is_opted_out=AsyncMock(return_value=False)
    )
    memory = MagicMock(get_page=AsyncMock(return_value=make_page()))
    interaction = make_interaction()
    # Any: the decorator hides that the callback takes the cog first.
    callback: Any = Gurt.me.callback

    asyncio.run(callback(Gurt(MagicMock(), service, MagicMock(), memory, AsyncMock()), interaction))

    service.get_usage.assert_awaited_once_with(10, 2)
    interaction.response.defer.assert_awaited_once_with(ephemeral=True)
    text = shown(interaction)["content"]
    assert text.startswith("You've used **5 of 20** replies today.")
    assert expected in text
    assert labels(interaction) == ["Delete one of these", "Delete all", "Opt out"]


def test_people_can_opt_out_after_confirming_and_opt_in_again() -> None:
    service = MagicMock(
        get_usage=AsyncMock(side_effect=UserError("You opted out.")),
        is_opted_out=AsyncMock(return_value=False),
        opt_out=AsyncMock(),
        opt_in=AsyncMock(),
    )
    memory = MagicMock(get_page=AsyncMock(return_value=MemoryPage([], 0, 1, 1)))
    first, ask, confirm, back = (make_interaction() for _ in range(4))

    async def press() -> None:
        panel = MePanel(first, service, memory)
        await panel.open()
        assert labels(first) == ["Opt out"]
        await panel.opt_out.callback(ask)
        service.opt_out.assert_not_awaited()

        service.is_opted_out.return_value = True
        await ask.response.send_message.await_args.kwargs["view"].confirm.callback(confirm)
        service.opt_out.assert_awaited_once_with(10, 2)
        assert labels(first) == ["Opt in"]
        assert shown(first)["content"] == "You opted out."

        service.is_opted_out.return_value = False
        await panel.opt_in.callback(back)

    asyncio.run(press())

    service.opt_in.assert_awaited_once_with(10, 2)
    assert labels(back) == ["Opt out"]


def test_wake_button_from_before_a_restart_still_works() -> None:
    async def press_old_button() -> tuple[AsyncMock, MagicMock]:
        bot = GurtBot()
        await bot.load_features()
        press = make_interaction()
        press.client = bot
        press.channel_id = 5
        press.user.mention = "<@2>"
        press.data = {"custom_id": "gurt:wake", "component_type": 2}
        with patch.object(ChatService, "wake", AsyncMock()) as wake:
            # Private, but it's the entry point discord.py uses for every button press.
            bot._connection._view_store.dispatch_view(2, "gurt:wake", press)  # pyright: ignore[reportPrivateUsage]
            await asyncio.sleep(0.05)
        return wake, press

    wake, press = asyncio.run(press_old_button())

    wake.assert_awaited_once_with(10, 5, 2, is_admin=True)
    press.response.edit_message.assert_awaited_once_with(view=None)
    assert press.followup.send.await_args.args == ("I'm back. <@2> woke me up.",)


def test_quiet_can_be_ended_with_a_button() -> None:
    service = MagicMock(quiet=AsyncMock(return_value=datetime(2026, 1, 10, 19, tzinfo=UTC)))
    interaction = make_interaction()
    interaction.channel_id = 5
    # Any: the decorator hides that the callback takes the cog first.
    callback: Any = Gurt.quiet.callback

    asyncio.run(
        callback(Gurt(MagicMock(), service, MagicMock(), MagicMock(), AsyncMock()), interaction)
    )

    service.quiet.assert_awaited_once_with(10, 5, 2, None)
    assert isinstance(interaction.response.send_message.await_args.kwargs["view"], WakeView)


def test_reply_with_text_is_watched_and_its_chat_noted_later() -> None:
    message = make_message(text="is soup a drink")
    cog, service = make_cog(Reply("no"))

    asyncio.run(cog.on_message(message))

    service.memory.watch_reply.assert_called_once_with(
        100, server_id=10, person_id=2, name="sam", said="is soup a drink", reply="no"
    )
    service.memory.note_visit.assert_awaited_once_with(10, 5, 5)


def test_reacting_is_not_worth_remembering() -> None:
    cog, service = make_cog(Reply(emoji="💀"))

    asyncio.run(cog.on_message(make_message()))

    service.memory.watch_reply.assert_not_called()
    service.memory.note_visit.assert_not_awaited()


@pytest.mark.parametrize("person_id", [None, 2])
def test_memories_can_be_deleted_one_by_one_or_all_at_once(person_id: int | None) -> None:
    memory = MagicMock(
        get_page=AsyncMock(return_value=make_page()), forget=AsyncMock(), forget_all=AsyncMock()
    )
    interaction, pick, ask, confirm = (make_interaction() for _ in range(4))

    async def press() -> None:
        panel = MemoryPanel(interaction, memory, person_id)
        await panel.open()
        assert labels(interaction) == ["Delete one of these", "Delete all"]
        assert [(option.label, option.value) for option in panel.delete_one.options] == [
            ("#4 is soup a drink", "4"),
            ("#3 sam puts *milk* in soup", "3"),
        ]
        # Private, but it's how discord.py records what someone picked.
        panel.delete_one._values = ["3"]  # pyright: ignore[reportPrivateUsage]
        await panel.delete_one.callback(pick)
        memory.forget.assert_awaited_once_with(10, 3, person_id)

        await panel.delete_all.callback(ask)
        memory.forget_all.assert_not_awaited()
        memory.get_page.return_value = MemoryPage([], 0, 1, 1)
        await ask.response.send_message.await_args.kwargs["view"].confirm.callback(confirm)

    asyncio.run(press())

    memory.get_page.assert_awaited_with(10, 1, person_id)
    assert shown(interaction)["embed"].description == (
        "**#4** 😂 “is soup a drink” → “no”\n**#3** <@2> puts \\*milk\\* in soup"
    )
    memory.forget_all.assert_awaited_once_with(10, person_id)
    # The panel now shows that nothing is left, without anything to press.
    assert shown(pick)["embed"].description == "Nothing yet."
    assert shown(pick)["view"] is None


def test_page_of_the_longest_memories_fits_in_a_message() -> None:
    now = datetime(2026, 1, 10, 19, tzinfo=UTC)
    memories = [Memory(2**40 + n, "*" * 150, "* " * 200, now, now, {}) for n in range(PAGE_SIZE)]
    memory = MagicMock(get_page=AsyncMock(return_value=MemoryPage(memories, 16, 1, 2)))
    interaction = make_interaction()

    async def show() -> None:
        panel = MemoryPanel(interaction, memory)
        await panel.open()
        assert labels(interaction) == ["Delete one of these", "Previous", "Next", "Delete all"]
        assert all(1 <= len(option.label) <= 100 for option in panel.delete_one.options)

    asyncio.run(show())

    assert len(shown(interaction)["embed"].description) <= 4096
