"""Общие фикстуры тестов (без сети: API GigaChat подменяется фейком)."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def project(tmp_path, monkeypatch):
    """Пустой проект-песочница, корень инструментов — tmp_path."""
    import tools

    monkeypatch.setattr(tools, "PROJECT_ROOT", tmp_path.resolve())
    return tmp_path
