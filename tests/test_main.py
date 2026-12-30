import logging
import re
from unittest.mock import MagicMock

import discord
import pytest

from gurtbot.__main__ import main
from gurtbot.core.bot import GurtBot


def test_missing_token_exits_with_a_clear_message(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)

    assert main() == 1
    assert "DISCORD_TOKEN is not set" in caplog.text


def test_version_is_logged_at_startup(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("DISCORD_TOKEN", "token")
    monkeypatch.setattr(GurtBot, "run", MagicMock())

    assert main() == 0
    assert re.search(r"Starting GurtBot \d+\.\d+\.\d+$", caplog.text, re.MULTILINE)


def test_rejected_token_exits_without_logging_it(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "wrong-token")
    monkeypatch.setattr(GurtBot, "run", MagicMock(side_effect=discord.LoginFailure("rejected")))

    assert main() == 1
    assert "Discord rejected DISCORD_TOKEN" in caplog.text
    assert "wrong-token" not in caplog.text


def test_disabled_privileged_intent_exits_with_a_clear_message(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "token")
    monkeypatch.setattr(
        GurtBot, "run", MagicMock(side_effect=discord.PrivilegedIntentsRequired(None))
    )

    assert main() == 1
    assert "Turn on Message Content Intent and Server Members Intent" in caplog.text
