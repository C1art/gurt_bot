from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def outside_project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Keeps the developer's real .env out of the tests.
    monkeypatch.chdir(tmp_path)
