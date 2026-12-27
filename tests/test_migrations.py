from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

ALEMBIC_INI = Path(__file__).parent.parent / "alembic.ini"


def test_migrations_have_at_most_one_head() -> None:
    script = ScriptDirectory.from_config(Config(ALEMBIC_INI))

    assert len(script.get_heads()) <= 1
