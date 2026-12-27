import os

from dotenv import find_dotenv, load_dotenv


class ConfigError(Exception):
    """A required setting is missing or invalid."""


def get_database_url() -> str:
    return _require("DATABASE_URL")


def get_discord_token() -> str:
    return _require("DISCORD_TOKEN")


def _require(name: str) -> str:
    # Real environment variables take precedence over .env.
    load_dotenv(find_dotenv(usecwd=True))
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"{name} is not set. Copy .env.example to .env or set it.")
    return value
