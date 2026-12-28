import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from gurtbot.features.chat.admin_cog import GurtAdmin, ResetView, StatusPanel
from gurtbot.features.chat.prompt import DEFAULT_PERSONALITY
from gurtbot.features.chat.schedule import Window
from gurtbot.features.chat.service import Status
from tests.features.chat.interactions import labels, make_interaction, make_page, shown


@pytest.mark.parametrize(
    ("is_online", "is_staying", "expected"),
    [
        (True, False, "Gurt is online right now."),
        (False, False, "Gurt is offline right now."),
        (True, True, "Gurt is still online because of a chat, until <t:1768071600:t> if"),
    ],
)
def test_status_shows_whether_gurt_is_online(
    is_online: bool, is_staying: bool, expected: str
) -> None:
    now = datetime(2026, 1, 10, 19, tzinfo=UTC)
    service = MagicMock(get_status=AsyncMock(return_value=Status(True, 3, 0.01)))
    joining = MagicMock(
        is_online=AsyncMock(return_value=is_online),
        get_leave_time=AsyncMock(return_value=now if is_staying else None),
        get_windows=AsyncMock(return_value=[Window(now, now + timedelta(hours=1))]),
    )
    interaction = make_interaction()

    # Any: the decorator hides that the callback takes the cog first.
    callback: Any = GurtAdmin.status.callback
    asyncio.run(callback(GurtAdmin(service, joining, MagicMock()), interaction))

    interaction.response.defer.assert_awaited_once_with(ephemeral=True)
    text = shown(interaction)["content"]
    assert expected in text
    assert "<t:1768071600:t>–<t:1768075200:t>" in text


def test_status_has_buttons_to_turn_chatting_off_and_on_and_to_test_it() -> None:
    service = MagicMock(get_status=AsyncMock(return_value=Status(True, 3, 0.01)), turn=AsyncMock())
    joining = MagicMock(
        is_online=AsyncMock(return_value=False),
        get_leave_time=AsyncMock(return_value=None),
        get_windows=AsyncMock(return_value=[]),
    )
    joining.force_online.return_value = datetime(2026, 1, 10, 19, tzinfo=UTC)
    first, off, on, force = (make_interaction() for _ in range(4))

    async def press() -> None:
        panel = StatusPanel(first, service, joining)
        await panel.open()
        assert labels(first) == ["Turn chatting off", "Force online"]
        service.get_status.return_value = Status(False, 3, 0.01)
        await panel.turn_off.callback(off)
        assert labels(off) == ["Turn chatting on", "Force online"]
        service.get_status.return_value = Status(True, 3, 0.01)
        await panel.turn_on.callback(on)
        assert labels(on) == ["Turn chatting off", "Force online"]
        await panel.force_online.callback(force)

    asyncio.run(press())

    assert "Chatting is off" in shown(off)["content"]
    assert [call.kwargs["on"] for call in service.turn.await_args_list] == [False, True]
    joining.force_online.assert_called_once_with(10)
    assert "<t:1768071600:T>" in force.followup.send.await_args.args[0]


def test_personality_can_be_read_edited_and_undone() -> None:
    service = MagicMock(
        get_personality=AsyncMock(return_value="Be a pirate."),
        set_personality=AsyncMock(),
        undo_personality=AsyncMock(),
    )
    interaction, edit, submit, undo = (make_interaction() for _ in range(4))
    # Any: the decorator hides that the callback takes the cog first.
    callback: Any = GurtAdmin.personality.callback

    async def press() -> None:
        await callback(GurtAdmin(service, MagicMock(), MagicMock()), interaction)
        panel = shown(interaction)["view"]
        await panel.edit.callback(edit)
        form = edit.response.send_modal.await_args.args[0]
        assert form.text.default == "Be a pirate."

        service.get_personality.return_value = DEFAULT_PERSONALITY
        await form.on_submit(submit)
        # Its buttons may have expired while someone was writing.
        assert panel.is_finished()
        assert not shown(submit)["view"].is_finished()
        await shown(submit)["view"].undo.callback(undo)

    asyncio.run(press())

    assert shown(interaction)["embed"].description == "Be a pirate."
    assert labels(interaction) == ["Edit", "Undo last change", "Reset to default"]
    service.set_personality.assert_awaited_once()
    assert shown(submit)["embed"].footer.text == "This is the default."
    service.undo_personality.assert_awaited_once_with(10)


def test_personality_is_only_reset_after_confirming() -> None:
    service = MagicMock(reset_personality=AsyncMock())
    memory = MagicMock(forget_all=AsyncMock())
    on_reset = AsyncMock()

    async def press(button: str) -> None:
        view = ResetView(make_interaction(), service, memory, on_reset)
        await getattr(view, button).callback(make_interaction())

    asyncio.run(press("cancel"))
    service.reset_personality.assert_not_awaited()
    on_reset.assert_not_awaited()
    asyncio.run(press("confirm"))
    service.reset_personality.assert_awaited_once_with(10, 2)
    memory.forget_all.assert_not_awaited()
    asyncio.run(press("confirm_and_delete"))
    assert service.reset_personality.await_count == 2
    memory.forget_all.assert_awaited_once_with(10)
    assert on_reset.await_count == 2


def test_admins_see_everyones_memories() -> None:
    memory = MagicMock(get_page=AsyncMock(return_value=make_page()))
    # Any: the decorator hides that the callback takes the cog first.
    callback: Any = GurtAdmin.memories.callback

    asyncio.run(callback(GurtAdmin(MagicMock(), MagicMock(), memory), make_interaction()))

    memory.get_page.assert_awaited_once_with(10, 1, None)
