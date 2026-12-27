import pytest

from gurtbot.core.config import ConfigError, get_discord_token


def test_discord_token_is_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "test-token")

    assert get_discord_token() == "test-token"


@pytest.mark.parametrize("value", [None, "", "  "])
def test_missing_discord_token_is_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    else:
        monkeypatch.setenv("DISCORD_TOKEN", value)

    with pytest.raises(ConfigError, match="DISCORD_TOKEN"):
        get_discord_token()
