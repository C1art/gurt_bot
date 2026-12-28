import os

from dotenv import find_dotenv, load_dotenv


class ConfigError(Exception):
    """A required setting is missing or invalid."""


def get_database_url() -> str:
    return _require("DATABASE_URL")


def get_discord_token() -> str:
    return _require("DISCORD_TOKEN")


def get_anthropic_api_key() -> str | None:
    return _read("ANTHROPIC_API_KEY") or None


def get_disabled_features() -> frozenset[str]:
    names = _read("DISABLED_FEATURES").split(",")
    return frozenset(name.strip() for name in names if name.strip())


def _require(name: str) -> str:
    value = _read(name)
    if not value:
        raise ConfigError(f"{name} is not set. Copy .env.example to .env or set it.")
    return value


def _read(name: str) -> str:
    # Real environment variables take precedence over .env.
    load_dotenv(find_dotenv(usecwd=True))
    return os.environ.get(name, "").strip()
